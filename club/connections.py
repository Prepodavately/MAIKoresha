import base64
import hashlib
import logging
import secrets
import time
from http.client import HTTPException
from urllib.parse import urlencode

import jwt
from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import providers
from .models import EmailCode, LinkedAccount, Membership
from .signin import cancel_registration_password, enter_account, pending_member, registration_page
from .access import member_only


logger = logging.getLogger(__name__)


def back_to_provider(provider):
    return redirect(reverse("edit_profile", query={"section": "settings"}, fragment="service-" + provider))


@member_only
@require_POST
def connect(request, member, provider):
    return start_flow(request, provider, "settings", member)


@require_POST
def public_connect(request, provider, intent):
    if request.user.is_authenticated:
        return redirect("home")
    member = pending_member(request)
    if intent == "register":
        if not member or member.registration_step != Membership.Step.METHOD:
            return registration_page(member)
        cancel_registration_password(request)
    else:
        member = None
    return start_flow(request, provider, intent, member)


def return_to_flow(request, provider, intent, level=None, message=None):
    if message:
        messages.add_message(request, level, message, extra_tags="service-" + provider if intent == "settings" else "")
    if intent == "settings":
        return back_to_provider(provider)
    return redirect("registration_method" if intent == "register" else "login")


def start_flow(request, provider, intent, member):
    label = LinkedAccount.Provider(provider).label
    if not providers.configured(provider):
        return return_to_flow(request, provider, intent, messages.ERROR, f"Администратору нужно настроить подключение {label}.")
    prefix = provider.upper()
    callback_url = getattr(settings, prefix + "_CALLBACK_URL") or request.build_absolute_uri(reverse(provider + "_callback"))
    verifier = secrets.token_urlsafe(48)
    flow = {
        "state": secrets.token_urlsafe(32), "verifier": verifier, "member": member.pk if member else None, "intent": intent,
        "callback": callback_url, "started": time.time(),
    }
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "client_id": getattr(settings, prefix + "_CLIENT_ID"), "redirect_uri": callback_url, "response_type": "code",
        "state": flow["state"], "code_challenge": challenge, "code_challenge_method": "S256",
    }
    if provider == "telegram":
        params["scope"] = "openid profile"
    else:
        params["scope"] = ""
    request.session[provider + "_link"] = flow
    return redirect(providers.AUTHORIZE_URLS[provider] + "?" + urlencode(params))


@never_cache
@require_GET
def callback(request, provider):
    label = LinkedAccount.Provider(provider).label
    flow = request.session.get(provider + "_link", {})
    intent = flow.get("intent", "settings")
    if not flow:
        intent = "settings" if request.user.is_authenticated else ("register" if pending_member(request) else "login")
    member = None
    if intent == "register":
        member = pending_member(request)
    elif intent == "settings" and request.user.is_authenticated:
        member = Membership.objects.filter(user=request.user, is_active=True).first()
    valid_actor = (intent == "login" and not request.user.is_authenticated) or (member and member.pk == flow.get("member"))
    if (not valid_actor or not flow or request.build_absolute_uri(request.path) != flow.get("callback")
            or not 0 <= time.time() - flow.get("started", 0) <= 600
            or not constant_time_compare(flow["state"], request.GET.get("state", ""))):
        return return_to_flow(request, provider, intent, messages.ERROR,
                              "Не удалось подтвердить запрос. Начните авторизацию ещё раз в том же браузере.")
    del request.session[provider + "_link"]
    code = request.GET.get("code")
    if request.GET.get("error") or not code:
        return return_to_flow(request, provider, intent, messages.INFO, f"Авторизация через {label} отменена.")
    exchange = {"code": code, "grant_type": "authorization_code", "redirect_uri": flow["callback"],
                "client_id": getattr(settings, provider.upper() + "_CLIENT_ID"), "code_verifier": flow["verifier"]}
    fetch = {"github": providers.github_identity, "telegram": providers.telegram_identity}
    try:
        data = fetch[provider](exchange, flow)
        with transaction.atomic():
            if intent == "login":
                account = LinkedAccount.objects.select_related("member__user").filter(
                    provider=provider, external_id=data["external_id"], member__is_active=True, member__user__is_active=True,
                ).first()
                if account:
                    return enter_account(request, account.member)
                messages.error(request, f"Этот аккаунт {label} не привязан. Войдите по почте МАИ.")
                return redirect("login")
            member = Membership.objects.select_for_update(of=("self",), no_key=True).filter(
                pk=member.pk, is_active=True, user__is_active=True,
            ).first()
            if not member or (intent == "register" and member.registration_step != Membership.Step.METHOD):
                return return_to_flow(request, provider, intent)
            LinkedAccount.objects.update_or_create(member=member, provider=provider, defaults=data)
            Membership.objects.filter(pk=member.pk, avatar_source__in=("auto", provider)).update(
                avatar_revision=F("avatar_revision") + 1)
            if intent == "register":
                member.registration_step = Membership.Step.PROFILE
                member.save(update_fields=["registration_step"])
                EmailCode.objects.filter(member=member, purpose="register").update(digest="", pending_password="")
                cancel_registration_password(request)
                return registration_page(member)
    except IntegrityError:
        return return_to_flow(request, provider, intent, messages.ERROR, f"Этот аккаунт {label} уже привязан к другому участнику.")
    except (OSError, HTTPException, ValueError, KeyError, TypeError, jwt.PyJWTError) as error:
        # Exception messages and URLs can contain provider credentials or personal data.
        logger.warning("OAuth callback failed provider=%s intent=%s stage=%s error=%s status=%s",
                       provider, intent, getattr(error, "stage", "identity"),
                       getattr(error, "category", type(error).__name__), getattr(error, "status", None))
        if provider == "telegram" and intent == "login":
            return return_to_flow(request, provider, intent, messages.ERROR,
                                  "Не удалось подтвердить вход через Telegram. Начните вход ещё раз или войдите по почте. "
                                  "Обновлять привязку в профиле не требуется.")
        return return_to_flow(request, provider, intent, messages.ERROR,
                              f"Не удалось подтвердить аккаунт {label}. Попробуйте ещё раз.")
    return return_to_flow(request, provider, intent, messages.SUCCESS, f"Аккаунт {label} подключён. Данные обновлены.")


@member_only
@require_POST
def disconnect(request, member, provider):
    with transaction.atomic():
        deleted, _ = member.linked_accounts.filter(provider=provider).delete()
        if deleted:
            Membership.objects.filter(pk=member.pk, avatar_source=provider).update(avatar_source="initials")
        if deleted and provider == "telegram":
            member.show_telegram = False
            member.save(update_fields=["show_telegram"])
    request.session.pop(provider + "_link", None)
    messages.success(request, f"Привязка {LinkedAccount.Provider(provider).label} удалена.")
    return back_to_provider(provider)


@member_only
@require_POST
def visibility(request, member, provider):
    value = request.POST.get("visible")
    if value not in {"0", "1"}:
        return HttpResponseBadRequest("Укажите видимость ссылки.")
    field = "show_" + provider
    setattr(member, field, value == "1")
    member.save(update_fields=[field])
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"visible": getattr(member, field)})
    label = LinkedAccount.Provider(provider).label
    messages.success(request, f"Показ ссылки {label} в профиле " + ("включён." if value == "1" else "выключен."))
    return back_to_provider(provider)
