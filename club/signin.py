from django.contrib.auth import login
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect

from .models import EmailCode, Membership


def profile_complete(member):
    profile = getattr(member, "profile", None)
    return bool(profile and profile.name.strip() and profile.study_group.strip())


def cancel_registration_password(request):
    key = request.session.pop("register_code", None)
    request.session.pop("registration_password", None)
    if key:
        EmailCode.objects.filter(pk=key, purpose="register").update(digest="", pending_password="")


def pending_member(request, *, lock=False):
    key = request.session.get("registration_member")
    if not key or request.user.is_authenticated:
        return None
    members = Membership.objects.select_related("user")
    if lock:
        members = members.select_for_update(of=("self",), no_key=True)
    return members.filter(pk=key, is_active=True, user__is_active=True, emails__kind="mai").exclude(
        registration_step=Membership.Step.COMPLETE,
    ).first()


def registration_page(member, *, personal_code=None):
    if not member:
        return redirect("register")
    if member.registration_step == Membership.Step.PROFILE:
        return redirect("registration_profile")
    return redirect("registration_email" if personal_code else "registration_method")


def enter_account(request, member):
    if member.registration_step != Membership.Step.COMPLETE:
        if request.session.get("registration_member") != member.pk:
            cancel_registration_password(request)
        request.session.cycle_key()
        rotate_token(request)
        request.session["registration_member"] = member.pk
        return registration_page(member, personal_code=request.session.get("register_code"))
    request.session.pop("registration_member", None)
    cancel_registration_password(request)
    login(request, member.user, backend="django.contrib.auth.backends.ModelBackend")
    return redirect("home" if profile_complete(member) else "complete_profile")
