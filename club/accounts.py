from ipaddress import ip_address

from django import forms
from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from .email_codes import LIFETIME, CodeError, consume, institution_email, issue
from .models import EmailCode, Membership
from .signin import enter_account, pending_member, registration_page
from .access import member_only


class EmailForm(forms.Form):
    email = forms.EmailField(label="Почта", max_length=254, widget=forms.EmailInput(attrs={"autocomplete": "email"}))

    def clean_email(self):
        return self.cleaned_data["email"].lower()


class PersonalEmailForm(EmailForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].label = "Личная почта"

    def clean_email(self):
        address = super().clean_email()
        if institution_email(address):
            raise forms.ValidationError("Укажите личную почту за пределами домена МАИ.")
        return address


class CodeForm(forms.Form):
    code = forms.RegexField(
        label="Код из письма", regex=r"^[0-9]{6}$", max_length=6,
        error_messages={"invalid": "Введите шесть цифр из письма."},
        widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric", "autofocus": True}),
    )


def client_source(request):
    source = request.META.get("REMOTE_ADDR", "")
    if settings.TRUST_PROXY and request.headers.get("X-Real-IP"):
        try:
            source = str(ip_address(request.headers["X-Real-IP"]))
        except ValueError:
            pass
    return source


def begin(request, address, purpose, member, *, pending_password="", invitation_id=None):
    key = issue(address, purpose, client_source(request), member, pending_password=pending_password, invitation_id=invitation_id)
    request.session[purpose + "_code"] = key
    return key


def start_login_code(request, address, start):
    begin(request, address, "login", None)
    request.session["code_start"] = start
    return redirect("login_code")


def resend(request, challenge, member, route):
    try:
        begin(request, challenge.address, challenge.purpose, member, pending_password=challenge.pending_password)
        messages.info(request, "Запрошен новый код.")
    except CodeError as exc:
        messages.error(request, str(exc))
    return redirect(route)


@never_cache
@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("account")
    member = pending_member(request)
    if member:
        return registration_page(member, personal_code=request.session.get("register_code"))
    if (request.method == "GET" and not request.GET.get("change")
            and request.session.get("code_start") == "register"
            and EmailCode.objects.filter(pk=request.session.get("login_code"), created__gt=timezone.now() - LIFETIME).exists()):
        return redirect("login_code")
    form = EmailForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        address = form.cleaned_data["email"]
        if not institution_email(address):
            form.add_error("email", f"Введите адрес @{settings.MAI_EMAIL_DOMAIN}.")
        else:
            try:
                return start_login_code(request, address, "register")
            except CodeError as exc:
                form.add_error(None, str(exc))
    return render(request, "entrance.html", {"form": form, "domain": settings.MAI_EMAIL_DOMAIN})


@member_only
def account_settings(request, member):
    return render_settings(request, member, EmailForm())


def render_settings(request, member, form):
    emails = {item.kind: item.address for item in member.emails.all()}
    return render(request, "account_settings.html", {
        "account_tab": "general", "profile": getattr(member, "profile", None),
        "emails": emails, "member": member, "form": form, "alert_choices": Membership.ProjectAlerts.choices,
    })


@member_only
@require_POST
def project_alerts(request, member):
    mode = request.POST.get("project_alerts")
    if mode in Membership.ProjectAlerts.values:
        member.project_alerts = mode
        member.save(update_fields=["project_alerts"])
        messages.success(request, "Настройки уведомлений сохранены.")
    else:
        messages.error(request, "Выберите режим уведомлений.")
    return redirect("account_settings")


@member_only
@require_POST
def backup_start(request, member):
    form = EmailForm(request.POST)
    if form.is_valid():
        address = form.cleaned_data["email"]
        if institution_email(address):
            form.add_error("email", "Укажите личную почту за пределами домена МАИ.")
        elif member.emails.filter(address=address).exists():
            form.add_error("email", "Этот адрес уже подтверждён.")
        else:
            try:
                current = member.recovery_email()
                if current:
                    begin(request, current.address, "reauth", member)
                    request.session["reauth_target"] = address
                    return redirect("backup_reauth")
                return begin_backup(request, member, address, previous=None)
            except CodeError as exc:
                form.add_error(None, str(exc))
    return render_settings(request, member, form)


def begin_backup(request, member, address, previous):
    begin(request, address, "backup", member)
    request.session["backup_from"] = previous
    request.session["backup_until"] = (timezone.now() + LIFETIME).timestamp()
    return redirect("backup_code")


@member_only
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
def backup_reauth(request, member):
    target = request.session.get("reauth_target")
    challenge = EmailCode.objects.filter(pk=request.session.get("reauth_code"), purpose="reauth", member=member).first()
    if not challenge or not target:
        return redirect("account_settings")
    if request.method == "POST" and "resend" in request.POST:
        return resend(request, challenge, member, "backup_reauth")
    form = CodeForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        if consume(challenge.pk, "reauth", form.cleaned_data["code"], member):
            request.session.pop("reauth_code")
            request.session.pop("reauth_target")
            try:
                previous = member.emails.filter(kind="personal", address=challenge.address).values_list("address", flat=True).first()
                return begin_backup(request, member, target, previous)
            except CodeError as exc:
                messages.error(request, str(exc))
                return redirect("account_settings")
        form.add_error("code", "Код неверен или больше не действует.")
    return render(request, "mail_code.html", {
        "form": form, "address": challenge.address, "reauth_target": target, "start": "account_settings",
        "mai_mail": institution_email(challenge.address),
    })


def verify(request, purpose, member=None):
    start = request.session.get("code_start", "login") if purpose == "login" else "account_settings"
    route = "login_code" if purpose == "login" else "backup_code"
    key = purpose + "_code"
    challenge = EmailCode.objects.filter(pk=request.session.get(key), purpose=purpose).first()
    if not challenge or (member and challenge.member_id != member.pk):
        return redirect(start)
    if purpose == "backup" and request.session.get("backup_until", 0) <= timezone.now().timestamp():
        messages.info(request, "Чтобы изменить личную почту, заново подтвердите свою личность.")
        return redirect(start)
    form = CodeForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and request.POST.get("resend"):
        return resend(request, challenge, member, route)
    elif request.method == "POST" and form.is_valid():
        user = consume(challenge.pk, purpose, form.cleaned_data["code"], member, expected_personal=request.session.get("backup_from"))
        if user:
            request.session.pop(key, None)
            if purpose == "login":
                return enter_account(request, user.membership)
            else:
                request.session.pop("backup_from", None)
                request.session.pop("backup_until", None)
                messages.success(request, "Личная почта подтверждена. Теперь по ней можно войти.")
            return redirect("account_settings")
        form.add_error("code", "Код неверен или больше не действует. Можно запросить новый.")
    return render(request, "mail_code.html", {
        "form": form, "address": challenge.address, "backup": purpose == "backup", "start": start,
        "mai_mail": institution_email(challenge.address),
    })


@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
def login_code(request):
    if request.user.is_authenticated:
        return redirect("account")
    return verify(request, "login")


@member_only
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
def backup_code(request, member):
    return verify(request, "backup", member)
