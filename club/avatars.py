from datetime import timedelta
from io import BytesIO

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST, require_safe
from PIL import Image, ImageOps

from .models import Membership, UploadedAvatar
from .thumbnails import cached_thumbnail, digest, download, private_webp, webp
from .access import member_only


def prepare_photo(upload):
    if upload.size > 5 * 1024 * 1024:
        raise ValidationError("Выберите фото размером до 5 МБ.")
    try:
        with Image.open(upload, formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.width * original.height > 16_000_000:
                raise ValidationError("Разрешение фото должно быть не больше 16 мегапикселей.")
            image = ImageOps.exif_transpose(original)
            side = min(512, image.width, image.height)
            square = ImageOps.fit(image.convert("RGBA"), (side, side), method=Image.Resampling.LANCZOS)
            output = Image.new("RGB", square.size, "white")
            output.paste(square, mask=square.getchannel("A"))
            buffer = BytesIO()
            output.save(buffer, format="JPEG", quality=86)
            return buffer.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValidationError("Не удалось прочитать фото. Выберите JPEG, PNG или WebP.") from error


@member_only
@require_POST
def set_avatar(request, member):
    target = reverse("edit_profile", query={"section": "settings"}, fragment="avatar")
    upload = request.FILES.get("photo")
    source = "upload" if upload else request.POST.get("avatar_source")
    try:
        image = prepare_photo(upload) if upload else None
        with transaction.atomic():
            member = Membership.objects.select_for_update().get(pk=member.pk)
            changed = ["avatar_source"]
            if source == "upload":
                if image is not None:
                    UploadedAvatar.objects.update_or_create(member=member, defaults={"image": image})
                    member.avatar_revision = F("avatar_revision") + 1
                    changed.append("avatar_revision")
                elif not UploadedAvatar.objects.filter(member=member).exists():
                    raise ValidationError("Сначала выберите файл с фотографией.")
            elif source not in ("auto", "initials"):
                account = member.linked_accounts.filter(provider=source).first()
                if not account or not account.photo:
                    raise ValidationError("У этого источника нет доступного фото.")
            member.avatar_source = source
            member.save(update_fields=changed)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, "Фото профиля сохранено.")
    return redirect(target)


@member_only
@require_GET
def uploaded_avatar(request, member, member_id):
    photos = UploadedAvatar.objects.all()
    if member.pk != member_id:
        photos = photos.filter(member__avatar_source="upload", member__is_active=True,
                               member__user__is_active=True, member__profile__isnull=False)
    photo = get_object_or_404(photos, member_id=member_id)
    return HttpResponse(bytes(photo.image), content_type="image/jpeg")


def thumbnail_bytes(owner, size=64):
    def load():
        if owner.avatar_source == "upload":
            data = UploadedAvatar.objects.filter(member=owner).values_list("image", flat=True).first()
            if not data:
                return b""
        else:
            data = download(owner.avatar_url, [
                "githubusercontent.com", "cdn-telegram.org", "telegram-cdn.org", "t.me", "telegram.org", "telesco.pe",
            ])
        return webp(BytesIO(data), (size, size))

    key = owner.thumbnail_key if size == 64 else digest(f"avatar:{size}:{owner.thumbnail_key}")
    return cached_thumbnail(key, load, report_pending=True, retry_missing_after=timedelta(days=1))


@member_only(image=True)
@require_safe
def avatar_thumbnail(request, member, member_id, version, size=64):
    if member.pk == member_id:
        owner = member
    else:
        owner = get_object_or_404(Membership, pk=member_id, is_active=True, user__is_active=True, profile__isnull=False)
    if version != owner.thumbnail_key:
        raise Http404
    data = thumbnail_bytes(owner, size)
    if not data:
        return HttpResponse(status=404)
    return private_webp(request, version, data)
