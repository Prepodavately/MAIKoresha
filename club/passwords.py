from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.contrib.auth.hashers import check_password, get_hasher, make_password
from django.db import connection, transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .accounts import CodeForm, EmailForm, begin, client_source, start_login_code
from .email_codes import LIFETIME, CodeError, checked_challenge, fingerprint, institution_email, notify_password_change
from .models import EmailCode, Membership, PasswordLoginAttempt, VerifiedEmail
from .signin import enter_account, pending_member, registration_page
from .access import member_only


THROTTLED = "Слишком много попыток входа. Попробуйте через 10 минут."
INVALID_CODE = "Код неверен или больше не действует."


class LoginForm(EmailForm):
    password = forms.CharField(label="Пароль", required=False, strip=False,
                               widget=forms.PasswordInput(attrs={"autocomplete": "current-password", "required": True}))


@transaction.atomic
def reserve_attempt(address, source):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(1280198985, 2)")
    attempts = PasswordLoginAttempt.objects
    address_key = fingerprint("club.password.address", address)
    source_key = fingerprint("club.password.source", source)
    attempts.filter(created__lt=timezone.now() - timedelta(minutes=10)).delete()
    if attempts.filter(address_key=address_key).count() >= 8 or attempts.filter(source=source_key).count() >= 60:
        return None
    return attempts.create(address_key=address_key, source=source_key)


@never_cache
@sensitive_post_parameters("password")
@require_http_methods(["GET", "POST"])
def sign_in(request):
    if request.user.is_authenticated:
        return redirect("home")
    if request.method == "GET" and request.GET.get("next"):
        member = pending_member(request)
        if member:
            return registration_page(member, personal_code=request.session.get("register_code"))
    form = LoginForm(request.POST if request.method == "POST" else None)
    form.fields["email"].widget.attrs["autocomplete"] = "username"
    personal = False
    valid = form.is_valid()
    address = form.cleaned_data.get("email") if form.is_bound else None
    if address:
        personal = not institution_email(address)
        if request.POST.get("use_code") == "1" or (
            not personal and not form.cleaned_data.get("password") and request.POST.get("auth_method") != "password"
        ):
            try:
                return start_login_code(request, address, "login")
            except CodeError as exc:
                form.add_error(None, str(exc))
        elif valid and not form.cleaned_data["password"]:
            form.add_error("password", "Введите пароль или выберите вход по коду.")
        elif valid:
            member = check_credentials(request, address, form)
            if member:
                return enter_account(request, member)
    return render(request, "sign_in.html", {"form": form, "domain": settings.MAI_EMAIL_DOMAIN, "personal": personal})


def check_credentials(request, address, form):
    attempt = reserve_attempt(address, client_source(request))
    if not attempt:
        form.add_error(None, THROTTLED)
        return None
    identities = VerifiedEmail.objects.filter(address=address, member__is_active=True, member__user__is_active=True)
    identity = identities.select_related("member__user").first()
    user = identity.member.user if identity else None
    encoded = user.password if user else make_password(None)
    password = form.cleaned_data["password"]

    def upgrade(raw):
        # A concurrent reset must win over an in-flight legacy hash upgrade.
        upgraded = make_password(raw)
        if get_user_model().objects.filter(pk=user.pk, password=encoded).update(password=upgraded):
            user.password = upgraded

    if check_password(password, encoded, setter=upgrade):
        if identities.filter(member__user_id=user.pk, member__user__password=user.password).exists():
            attempt.delete()
            return identity.member
    elif encoded.startswith("pbkdf2_sha256$"):
        # During migration a rejected login does one PBKDF2 and one Argon2
        # operation for both formats, including unknown and passwordless users.
        get_hasher("pbkdf2_sha256").harden_runtime(password, encoded)
        make_password(password)
    else:
        make_password(password, hasher="pbkdf2_sha256")
    form.add_error(None, "Неверная почта или пароль.")
    return None


@never_cache
@require_http_methods(["GET", "POST"])
def reset_start(request):
    form = EmailForm(request.POST if request.method == "POST" else None)
    form.fields["email"].label = "Подтверждённая личная почта"
    if request.method == "POST" and form.is_valid():
        return request_reset(request, form.cleaned_data["email"])
    return render(request, "password_form.html", {"form": form, "stage": "reset"})


def request_reset(request, address):
    if address != request.session.get("reset_address"):
        request.session.pop("reset_code", None)
    request.session["reset_address"] = address
    request.session.pop("reset_proof", None)
    try:
        begin(request, address, "reset", None)
    except CodeError:
        pass  # The same confirmation screen also covers throttled and unregistered addresses.
    return redirect("reset_code")


@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
def reset_code(request):
    address = request.session.get("reset_address")
    if not address:
        return redirect("reset_start")
    if request.method == "POST" and "resend" in request.POST:
        return request_reset(request, address)
    form = CodeForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        with transaction.atomic():
            challenge = checked_challenge(request.session.get("reset_code"), "reset", form.cleaned_data["code"])
            if challenge and challenge.address == address:
                # The DB-backed session holds only a keyed proof tied to this
                # challenge. Keep the code live until the password write commits.
                request.session["reset_proof"] = challenge.digest
                return redirect("reset_finish")
        form.add_error("code", INVALID_CODE)
    return render(request, "password_form.html", {"form": form, "stage": "code", "address": address})


def save_new_password(form, member, address):
    user = form.save(commit=False)
    user.save(update_fields=["password"])
    EmailCode.objects.filter(member=member, purpose__in=("reset", "login", "reauth", "backup")).exclude(digest="").update(digest="")
    if address:
        # Leave the source's failed attempts in its own rate limit window.
        PasswordLoginAttempt.objects.filter(address_key=fingerprint("club.password.address", address)).update(address_key="")
        notify_password_change(member, address)
    return user


@never_cache
@sensitive_post_parameters("new_password1", "new_password2")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def reset_finish(request):
    key = request.session.get("reset_code")
    proof = request.session.get("reset_proof")
    if not key or not proof:
        return redirect("reset_code")
    address = request.session["reset_address"]
    member = Membership.objects.select_for_update(of=("self", "user"), no_key=True).select_related("user").filter(
        emails__kind="personal", emails__address=address, is_active=True, user__is_active=True,
    ).first()
    challenge = EmailCode.objects.select_for_update().filter(
        pk=key, member=member, address=address, purpose="reset", created__gt=timezone.now() - LIFETIME, attempts__lt=5,
    ).first()
    if not member or not challenge or not constant_time_compare(challenge.digest, proof):
        request.session.pop("reset_proof", None)
        messages.error(request, INVALID_CODE)
        return redirect("reset_code")
    form = SetPasswordForm(member.user, request.POST if request.method == "POST" else None)
    if form.is_valid():
        save_new_password(form, member, address)
        if request.user.is_authenticated:
            logout(request)
        else:
            for name in ("reset_address", "reset_code", "reset_proof"):
                request.session.pop(name, None)
        messages.success(request, "Пароль изменён. Войдите с новым паролем.")
        return redirect("login")
    return render(request, "password_form.html", {"form": form, "stage": "new"})


class CurrentPasswordForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].label = "Текущий пароль"

    def clean_old_password(self):
        value = self.cleaned_data["old_password"]
        if not check_password(value, self.user.password):
            raise forms.ValidationError("Текущий пароль введён неверно.")
        return value


@member_only
@sensitive_post_parameters("old_password", "new_password1", "new_password2")
@require_http_methods(["GET", "POST"])
def change_password(request, member):
    identity = member.recovery_email()
    address = identity.address if identity else None
    if not member.user.has_usable_password():
        personal = address if identity and identity.kind == "personal" else None
        if personal and request.method == "POST":
            return request_reset(request, personal)
        return render(request, "password_form.html", {"stage": "setup", "address": personal})
    if request.method == "POST":
        attempt = reserve_attempt(address or member.user.username, client_source(request))
        if not attempt:
            form = CurrentPasswordForm(member.user)
            messages.error(request, THROTTLED)
        else:
            with transaction.atomic():
                member = Membership.objects.select_for_update(no_key=True).select_related("user").get(pk=member.pk)
                form = CurrentPasswordForm(member.user, request.POST)
                if form.is_valid():
                    # The verified recovery address may have changed while waiting for the lock.
                    identity = member.recovery_email()
                    user = save_new_password(form, member, identity.address if identity else None)
                    update_session_auth_hash(request, user)
                    attempt.delete()
                    messages.success(request, "Пароль изменён.")
                    return redirect("account_settings")
                if "old_password" not in form.errors:
                    attempt.delete()
    else:
        form = CurrentPasswordForm(member.user)
    return render(request, "password_form.html", {"form": form, "stage": "change"})
