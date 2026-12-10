import base64
import gzip
import hashlib
import io
import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from . import providers
from .models import Membership, Profile, Skill


@override_settings(TELEGRAM_CLIENT_ID="1234", TELEGRAM_CLIENT_SECRET="tg-secret")
class ConnectionTests(TestCase):
    def setUp(self):
        self.member = Membership.objects.create(user=get_user_model().objects.create_user("member"), is_active=True)
        self.client.force_login(self.member.user)

    def start(self, provider, *, action="connect"):
        result = self.client.post(reverse(provider + "_" + action))
        self.assertEqual(result.status_code, 302)
        return {key: values[0] for key, values in parse_qs(urlsplit(result.url).query).items()}

    def profile(self):
        return Profile.objects.create(member=self.member, name="Имя в клубе", study_group="М8О-103БВ-26")

    def test_retired_provider_routes_return_404(self):
        for action in ("connect", "callback", "disconnect", "visibility"):
            with self.subTest(action=action):
                request = self.client.get if action == "callback" else self.client.post
                self.assertEqual(request(f"/account/hh/{action}/").status_code, 404)
        for intent in ("login", "register"):
            self.assertEqual(self.client.post(f"/{intent}/hh/").status_code, 404)

    def telegram(self, claims=None, *, params=None, sign_with_other_key=False):
        if params is None:
            params = self.start("telegram")
        self.assertEqual(params["scope"], "openid profile")
        now = int(time.time())
        payload = {"sub": "subject42", "aud": "1234", "iss": providers.TELEGRAM_ISSUER, "iat": now, "exp": now + 600,
                   "id": 987654321, "given_name": "Антон", "family_name": "Ли", "preferred_username": "anton_mai",
                   **(claims or {})}
        signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if sign_with_other_key else signing_key
        signed = jwt.encode(payload, signing_key, algorithm="RS256", headers={"kid": "sample"})
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
        keys = jwt.PyJWKClient(providers.telegram_keys.uri)
        with (
            patch.object(providers, "read_json", return_value={"id_token": signed}) as exchange,
            patch.object(providers, "telegram_keys", keys),
            patch.object(keys, "fetch_data", return_value={"keys": [{**jwk, "kid": "sample", "alg": "RS256"}]}),
        ):
            response = self.client.get(reverse("telegram_callback"), {"code": "authorized", "state": params["state"]})
            form = exchange.call_args.kwargs["form"]
            self.assertEqual(form["redirect_uri"], params["redirect_uri"])
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            self.assertEqual(base64.urlsafe_b64encode(digest).decode().rstrip("="), params["code_challenge"])
            self.assertEqual(params["code_challenge_method"], "S256")
            return response

    def test_telegram_link_then_login_with_changed_handle(self):
        self.profile()
        params = self.start("telegram")
        # A stale return from another tab must not discard this tab's request.
        with patch.object(providers, "read_json") as exchange:
            self.client.get(reverse("telegram_callback"), {"state": "obsolete", "code": "old"}, follow=True)
            exchange.assert_not_called()
        response = self.telegram(params=params)
        settings_url = reverse("edit_profile") + "?section=settings#service-telegram"
        self.assertRedirects(response, settings_url, fetch_redirect_response=False)
        page = self.client.get(settings_url)
        row = page.content.decode().split('id="service-telegram">', 1)[1].split("</article>", 1)[0]
        self.assertIn("Аккаунт Telegram подключён", row)
        self.assertIn("Отвязать Telegram", row)
        self.assertNotIn("Привязать Telegram", row)
        self.assertEqual(self.member.linked_accounts.get().external_id, "subject42")

        self.client.logout()
        params = self.start("telegram", action="login")
        response = self.telegram({"preferred_username": "renamed"}, params=params)
        self.assertRedirects(response, reverse("home"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.member.user_id)

    def test_next_day_login_with_cold_keys_and_compressed_responses(self):
        self.profile()
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        class Yesterday(datetime):
            @classmethod
            def now(cls, tz=None):
                return yesterday.astimezone(tz)

        with patch("jwt.api_jwt.datetime", Yesterday):
            self.telegram({"iat": int(yesterday.timestamp()), "exp": int(yesterday.timestamp()) + 600})
        link = self.member.linked_accounts.get()
        self.client.logout()

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
        jwks = {"keys": [{**jwk, "kid": "today", "alg": "RS256"}]}
        now = int(time.time())
        token = jwt.encode({"iss": providers.TELEGRAM_ISSUER, "sub": link.external_id, "aud": "1234",
                            "iat": now, "exp": now + 600}, key, algorithm="RS256", headers={"kid": "today"})
        keys = providers.TelegramSigningKeys(providers.telegram_keys.uri)
        responses = [io.BytesIO(gzip.compress(json.dumps(obj).encode())) for obj in ({"id_token": token}, jwks)]
        params = self.start("telegram", action="login")
        with patch.object(providers, "telegram_keys", keys), patch.object(
            providers, "open_provider_request", side_effect=[responses[0], TimeoutError(), responses[1]],
        ) as http:
            page = self.client.get(reverse("telegram_callback"), {"state": params["state"], "code": "fresh"})
            self.assertRedirects(page, reverse("home"))
            self.assertEqual(keys.get_signing_key("today").key_id, "today")
            self.assertEqual([call.args[0].full_url for call in http.call_args_list],
                             [providers.TELEGRAM_ISSUER + "/token", keys.uri, keys.uri])
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.member.user_id)
        self.assertEqual(self.member.linked_accounts.get().pk, link.pk)

    def test_signed_telegram_visibility_toggles_and_disconnect(self):
        profile = self.profile()
        self.client.post(reverse("telegram_visibility"), {"visible": "1"})
        self.telegram()
        page = reverse("person", args=[profile.pk])
        self.assertContains(self.client.get(page), 'href="https://t.me/anton_mai"')
        self.assertEqual(self.member.linked_accounts.get().details["name"], "Антон Ли")
        edit = self.client.get(reverse("edit_profile")).context["form"]
        self.assertNotIn("telegram_username", edit.fields)
        self.client.post(reverse("edit_profile"), {"name": profile.name, "study_group": profile.study_group,
                                                  "skills": [Skill.objects.first().pk]})
        self.assertContains(self.client.get(page), "t.me/anton_mai")
        self.client.post(reverse("telegram_visibility"), {"visible": "0"})
        self.telegram()
        self.assertNotContains(self.client.get(page), "t.me/anton_mai")
        self.client.post(reverse("telegram_disconnect"))
        self.assertFalse(self.member.linked_accounts.exists())

    def test_missing_handle_still_imports_names_for_new_profile(self):
        self.telegram(claims={"preferred_username": None})
        self.assertEqual(self.member.linked_accounts.get().url, "")
        form = self.client.get(reverse("edit_profile")).context["form"]
        self.assertEqual(form["name"].value(), "Антон Ли")
        self.assertNotIn("show_telegram", form.fields)
        self.assertContains(self.client.get(reverse("edit_profile")), "публичное имя пользователя")

    def test_unverified_telegram_responses_never_attach(self):
        for claims in ({"aud": "other"}, {"exp": 1}, {"iss": "other"}):
            with self.subTest(claims=claims):
                self.telegram(claims)
                self.assertFalse(self.member.linked_accounts.exists())
        self.telegram(sign_with_other_key=True)
        self.assertFalse(self.member.linked_accounts.exists())

    def test_preexisting_telegram_request_still_requires_its_nonce(self):
        for claims in ({}, {"nonce": "different"}, {"nonce": "requested"}):
            with self.subTest(claims=claims):
                params = self.start("telegram")
                session = self.client.session
                session["telegram_link"]["nonce"] = "requested"
                session.save()
                self.telegram(claims, params=params)
                self.assertEqual(self.member.linked_accounts.exists(), claims.get("nonce") == "requested")

    def test_telegram_callback_failure_shows_at_button_and_logs_only_category(self):
        params = self.start("telegram")
        with patch.object(providers, "read_json", side_effect=TimeoutError("private upstream text")), self.assertLogs(
            "club.connections", level="WARNING",
        ) as logs:
            page = self.client.get(reverse("telegram_callback"), {"state": params["state"], "code": "private-code"}, follow=True)
        row = page.content.decode().split('id="service-telegram">', 1)[1].split("</article>", 1)[0]
        self.assertIn("Не удалось подтвердить аккаунт Telegram", row)
        self.assertContains(page, "Не удалось подтвердить аккаунт Telegram", count=1)
        self.assertIn("Привязать Telegram", row)
        self.assertFalse(self.member.linked_accounts.exists())
        self.assertIn("error=TimeoutError", logs.output[0])
        self.assertIn("stage=token", logs.output[0])
        self.assertNotIn("private", logs.output[0])

    @override_settings(ALLOWED_HOSTS=["testserver", "alias.example"])
    def test_callback_uses_the_same_origin_as_authorization(self):
        params = self.start("telegram")
        query = {"state": params["state"], "code": "fixture"}
        with patch.object(providers, "telegram_identity") as exchange:
            response = self.client.get(reverse("telegram_callback"), query, HTTP_HOST="alias.example")
            self.assertEqual(response.status_code, 302)
            exchange.assert_not_called()
        self.telegram(params=params)
        self.assertTrue(self.member.linked_accounts.exists())

    def test_imported_profile_combines_sources_and_updates_after_disconnect(self):
        self.member.linked_accounts.create(provider="telegram", external_id="11", details={
            "name": "Анна Ли", "first_name": "Анна",
        })
        self.member.linked_accounts.create(provider="github", external_id="12", details={"name": "Анна Ли", "repos": 3})
        result = self.client.get(reverse("edit_profile"))
        fields = {field["key"]: field for field in result.context["imported_fields"]}
        self.assertEqual(len(fields["name"]["values"]), 1)
        self.assertCountEqual(fields["name"]["values"][0]["sources"], ["GitHub", "Telegram"])
        self.assertEqual(fields["repos"]["values"][0]["label"], "3")
        self.assertIn("first_name", fields)
        self.client.post(reverse("telegram_disconnect"))
        result = self.client.get(reverse("edit_profile"))
        self.assertNotIn("first_name", [field["key"] for field in result.context["imported_fields"]])
        self.assertContains(result, "Анна Ли")
        self.assertNotContains(result, "Рост и вес")
        self.assertEqual(self.client.get("/account/measurements/").status_code, 404)

    def test_manual_links_work_without_provider_credentials(self):
        form = {"name": "Тест", "study_group": "М8О-103БВ-26", "skills": [Skill.objects.first().pk],
                "github_url": "https://github.com/example", "telegram_username": "example"}
        url = reverse("edit_profile")
        self.client.post(reverse("telegram_visibility"), {"visible": "1"})
        self.client.post(url, {**form, "hh_url": "https://hh.ru/resume/old-form"})
        profile = Profile.objects.get(member=self.member)
        page = self.client.get(reverse("person", args=[profile.pk]))
        self.assertNotContains(page, "hh.ru")
        for provider_url in ["https://github.com/example", "https://t.me/example"]:
            self.assertContains(page, f'href="{provider_url}"')
        self.assertFalse(self.member.linked_accounts.exists())

    def test_admin_can_open_profile_with_linked_accounts(self):
        profile = self.profile()
        self.member.linked_accounts.create(provider="telegram", external_id="32", url="https://t.me/member")
        admin = get_user_model().objects.create_superuser("club-admin", password="example-admin-password")
        self.client.force_login(admin)
        self.assertContains(self.client.get(reverse("admin:club_profile_change", args=[profile.pk])), profile.name)

    def test_settings_are_private_and_public_preview_matches_visitor(self):
        profile = self.profile()
        links = {"github": "https://github.com/student", "telegram": "https://t.me/student"}
        for provider, url in links.items():
            self.member.linked_accounts.create(provider=provider, external_id="11", url=url, details={"bio": "Личные сведения"})
        self.member.emails.create(address="private@example.org", kind="personal")
        self.client.post(reverse("telegram_visibility"), {"visible": "1"})
        viewer = Membership.objects.create(user=get_user_model().objects.create_user("other-viewer"), is_active=True)
        visitor = self.client_class()
        visitor.force_login(viewer.user)
        for provider in links:
            self.client.post(reverse(provider + "_visibility"), {"visible": "0", "member": viewer.pk})
            preview = self.client.get(reverse("person", args=[profile.pk]))
            public = visitor.get(reverse("person", args=[profile.pk]))
            settings = self.client.get(reverse("account_settings"))
            editor = self.client.get(reverse("edit_profile"), {"section": "settings"})
            self.assertNotContains(editor, f'href="{reverse("projects:new")}"')
            self.assertNotContains(editor, f'href="{reverse("projects:mine")}"')
            for page in (preview, public):
                self.assertNotContains(page, links[provider])
                for text in ("Личные сведения", "private@example.org", "Редактировать профиль", "Привязанные аккаунты"):
                    self.assertNotContains(page, text)
                for other, url in links.items():
                    if other != provider:
                        identity = page.content.decode().split('<div class="identity">')[1].split('<div class="tags">')[0]
                        self.assertIn(f'href="{url}"', identity)
            self.assertContains(editor, links[provider])
            self.assertContains(editor, "Личные сведения")
            self.assertNotContains(settings, 'id="connections"')
            self.assertNotContains(settings, "Личные сведения")
            self.assertContains(settings, "private@example.org")
            self.client.post(reverse(provider + "_visibility"), {"visible": "1"})
            self.assertContains(visitor.get(reverse("person", args=[profile.pk])), links[provider])
        viewer.refresh_from_db()
        self.assertTrue(viewer.show_github)
        self.assertFalse(viewer.show_telegram)

    def test_editor_only_shows_own_services_and_links_controls_to_the_right_form(self):
        editor_url = reverse("edit_profile") + "?section=settings"
        editor = self.client.get(editor_url)
        self.assertNotIn("hh_url", editor.context["form"].fields)
        self.assertNotContains(editor, "hh.ru")
        for key, field in (("github", "github_url"), ("telegram", "telegram_username")):
            self.assertContains(editor, f'id="service-{key}"')
            self.assertEqual(editor.context["form"][field].field.widget.attrs["form"], "editor-form")
            response = self.client.post(reverse(key + "_visibility"), {"visible": "1"})
            self.assertRedirects(response, editor_url + "#service-" + key)
            response = self.client.post(reverse(key + "_visibility"), {"visible": "0"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual(response.json(), {"visible": False})
        self.assertFalse(Profile.objects.filter(member=self.member).exists())
        self.assertContains(editor, 'form="editor-form" type="submit"')
        self.assertNotContains(self.client.get(reverse("account_settings")), 'id="connections"')
        self.member.linked_accounts.create(provider="github", external_id="456", url="https://github.com/club",
                                           details={"bio": "Импорт для владельца"})
        other = get_user_model().objects.create_user("second")
        Membership.objects.create(user=other, is_active=True)
        self.client.force_login(other)
        self.assertNotContains(self.client.get(editor_url), "Импорт для владельца")

    def test_manual_links_respect_pre_profile_preferences_and_refresh(self):
        self.assertContains(self.client.get(reverse("account")), "Заполнить профиль")
        url = reverse("github_visibility")
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {"visible": "bad"}).status_code, 400)
        self.client.post(url, {"visible": "0"})
        profile = self.profile()
        profile.github_url = "https://github.com/manual"
        profile.save()
        preview = reverse("person", args=[profile.pk])
        self.assertNotContains(self.client.get(preview), profile.github_url)
        self.member.linked_accounts.create(provider="github", external_id="88", url="https://github.com/verified")
        self.assertNotContains(self.client.get(preview), "https://github.com/verified")
        self.client.post(reverse("github_disconnect"))
        self.assertNotContains(self.client.get(preview), profile.github_url)
        self.client.post(reverse("github_visibility"), {"visible": "1"})
        self.assertContains(self.client.get(preview), profile.github_url)
