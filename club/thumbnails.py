import hashlib
from datetime import timedelta
from functools import wraps
from http.client import HTTPException
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, get_conditional_response, patch_vary_headers
from PIL import Image, ImageOps

from .models import CachedThumbnail


MAX_BYTES = 5 * 1024 * 1024


class ThumbnailPending(Exception):
    """Another request is filling the shared cache entry."""


def image_errors_uncached(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except ThumbnailPending:
            response = HttpResponse(status=503, headers={"Retry-After": "1"})
        except Http404:
            response = HttpResponse(status=404)
        if response.status_code not in (200, 304):
            add_never_cache_headers(response)
        return response
    return wrapped


def digest(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def private_webp(request, version, content):
    """Revalidate after the caller has established permission and the image version."""
    etag = f'"{version}"'
    response = HttpResponse(content_type="image/webp", headers={"ETag": etag, "Cache-Control": "private, no-cache"})
    patch_vary_headers(response, ["Cookie"])
    response = get_conditional_response(request, etag=etag, response=response)
    if response.status_code == 200:
        image = content() if callable(content) else content
        if not image:
            return HttpResponse(status=404)
        response.content = bytes(image)
    return response


def webp(source, size, *, min_size=None):
    try:
        with Image.open(source, formats=["JPEG", "PNG", "WEBP", "GIF"]) as image:
            if min_size and (image.width < min_size[0] or image.height < min_size[1] or image.width > image.height * 5):
                raise ValidationError("Изображение слишком маленькое или слишком широкое для обложки.")
            if image.width * image.height > 16_000_000:
                raise ValidationError("Максимальное разрешение — 16 мегапикселей.")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            thumb = ImageOps.fit(image, size, method=Image.Resampling.LANCZOS)
            output = BytesIO()
            thumb.save(output, "WEBP", quality=78, method=4)
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValidationError("Не удалось прочитать изображение.") from error


def download(url, allowed_domains, *, head_only=False, accept=None, timeout=4):
    """Make an anonymous HTTPS request. Validate every redirect before following it."""
    def check(address):
        parsed = urlsplit(address)
        if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
                or parsed.port not in (443, None) or not any(
                    parsed.hostname == domain or (parsed.hostname or "").endswith("." + domain)
                    for domain in allowed_domains)):
            raise ValueError("Unsupported image host")

    class Redirect(HTTPRedirectHandler):
        max_redirections = 3

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            check(urljoin(req.full_url, newurl))
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    check(url)
    headers = {"User-Agent": "MAIKoresha/1.0"}
    if accept:
        headers["Accept"] = accept
    request = Request(url, headers=headers)
    with build_opener(Redirect()).open(request, timeout=timeout) as response:
        if head_only:
            return response.read(256 * 1024)
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Image too large")
        return data


def cached_thumbnail(key, load, *, refresh=False, existing_only=False, report_pending=False, retry_missing_after=None):
    """Lease a cache miss outside the network request, including across worker processes."""
    def current(row):
        if report_pending and row.loading and not row.image:
            raise ThumbnailPending()
        return bytes(row.image)

    now = timezone.now()

    def reusable(row):
        if refresh:
            return False
        if row.retry_at is not None:
            return row.retry_at > now
        # Older failed avatar requests have an empty image and no retry date.
        return bool(row.image) or retry_missing_after is None

    hit = CachedThumbnail.objects.filter(pk=key).first()
    if existing_only and hit is None:
        return b""
    if hit is not None and reusable(hit):
        return current(hit)
    lease = now + timedelta(seconds=45)
    with transaction.atomic():
        row, created = CachedThumbnail.objects.select_for_update().get_or_create(
            pk=key, defaults={"retry_at": lease, "loading": True})
        if not created:
            if reusable(row):
                return current(row)
            row.retry_at = lease
            row.loading = True
            row.save(update_fields=["retry_at", "loading"])
    retry = None
    try:
        image = load()
    except HTTPError as error:
        image = b""
        if error.code not in (404, 410):
            retry = timezone.now() + timedelta(minutes=10)
    except (OSError, URLError, HTTPException):
        image, retry = b"", timezone.now() + timedelta(minutes=10)
    except (ValidationError, ValueError, KeyError, TypeError):
        image = b""
    if not image and retry is None and retry_missing_after is not None:
        retry = timezone.now() + retry_missing_after
    CachedThumbnail.objects.filter(pk=key, retry_at=lease).update(image=image, retry_at=retry, loading=False)
    return image
