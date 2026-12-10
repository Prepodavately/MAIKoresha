from functools import wraps

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .accounts import CodeForm, PersonalEmailForm, begin
from .email_codes import CodeError, InactiveInvitation, redeem_invitation
from .models import EmailCode, RegistrationInvitation
from .signin import enter_account


def unavailable(request):
    return render(request, "invitation_accept.html", status=410)


def invitation_required(view):
    @wraps(view)
    def checked(request):
        invitation = RegistrationInvitation.objects.filter(pk=request.session.get("invitation_id")).first()
        if not invitation or not invitation.active:
            return unavailable(request)
        if request.user.is_authenticated:
            return render(request, "invitation_accept.html", {"signed_in": True})
        return view(request, invitation)
    return checked


@never_cache
@sensitive_post_parameters("token")
@require_http_methods(["GET", "HEAD", "POST"])
def open_link(request):
    if request.method != "POST":
        return render(request, "invitation_open.html")
    token = request.POST.get("token", "")
    invitation_id = None
    if len(token) == 43:
        invitation_id = RegistrationInvitation.objects.filter(
            digest=RegistrationInvitation.token_digest(token),
        ).values_list("pk", flat=True).first()
    if invitation_id != request.session.get("invitation_id"):
        request.session.pop("invite_code", None)
    request.session["invitation_id"] = invitation_id
    return redirect("invitation_accept")


@never_cache
@require_http_methods(["GET", "POST"])
@invitation_required
def accept(request, invitation):
    form = PersonalEmailForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            begin(request, form.cleaned_data["email"], "invite", None, invitation_id=invitation.pk)
            return redirect("invitation_code")
        except InactiveInvitation:
            return unavailable(request)
        except CodeError as exc:
            form.add_error(None, str(exc))
    return render(request, "invitation_accept.html", {"form": form})


@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@invitation_required
def confirm(request, invitation):
    challenge = EmailCode.objects.filter(pk=request.session.get("invite_code"), purpose="invite", invitation=invitation).first()
    if not challenge:
        return redirect("invitation_accept")
    form = CodeForm(request.POST if request.method == "POST" else None)
    try:
        if request.method == "POST" and "cancel" in request.POST:
            EmailCode.objects.filter(pk=challenge.pk).update(digest="")
            request.session.pop("invite_code", None)
            return redirect("invitation_accept")
        if request.method == "POST" and "resend" in request.POST:
            begin(request, challenge.address, "invite", None, invitation_id=invitation.pk)
            messages.info(request, "Запрошен новый код.")
            return redirect("invitation_code")
        if form.is_valid():
            member = redeem_invitation(invitation.pk, challenge.pk, form.cleaned_data["code"])
            request.session.pop("invite_code", None)
            request.session.pop("invitation_id", None)
            if member is None:
                messages.info(request, "Эта почта уже привязана к аккаунту. Войдите привычным способом.")
                return redirect("login")
            return enter_account(request, member)
    except InactiveInvitation:
        return unavailable(request)
    except CodeError as exc:
        if "resend" in request.POST:
            messages.error(request, str(exc))
            return redirect("invitation_code")
        form.add_error("code", str(exc))
    return render(request, "mail_code.html", {
        "form": form, "address": challenge.address, "backup": True, "cancel_registration": True,
    })
