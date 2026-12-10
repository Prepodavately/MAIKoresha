from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .email_codes import LIFETIME, CodeError, deliver_next, redeem_invitation
from .models import EmailCode, GroupDirectoryEntry, LinkedAccount, Membership, Profile, RegistrationInvitation, VerifiedEmail
from .test_accounts import latest_code


@override_settings(QUEUE_EMAIL=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   GITHUB_CLIENT_ID="test", GITHUB_CLIENT_SECRET="test",
                   TELEGRAM_CLIENT_ID="test", TELEGRAM_CLIENT_SECRET="test")
class RegistrationTests(TestCase):
    mai = "new@mai.education"
    personal = "personal@example.org"
    password = "a local test password 2026"
    student = {"first_name": "Анна", "last_name": "Ли", "course": "1", "group": "М8О-103БВ-26"}

    def verify_mai(self):
        self.assertRedirects(self.client.post(reverse("register"), {"email": self.mai}), reverse("login_code"))
        self.assertRedirects(self.client.post(reverse("login_code"), {"code": latest_code()}), reverse("registration_method"))
        return Membership.objects.get()

    def verify_personal(self):
        member = self.verify_mai()
        self.assertRedirects(self.client.post(reverse("registration_method"), {
            "email": self.personal, "password": self.password,
        }), reverse("registration_email"))
        self.assertFalse(member.emails.filter(kind="personal").exists())
        self.assertFalse(member.user.has_usable_password())
        self.assertRedirects(self.client.post(reverse("registration_email"), {"code": latest_code()}), reverse("registration_profile"))
        return member

    def start_oauth(self, provider, intent):
        response = self.client.post(reverse(provider + "_" + intent))
        return parse_qs(urlsplit(response.url).query)["state"][0]

    def test_primary_verification_required_for_all_methods(self):
        for route in ("registration_method", "registration_email", "github_register", "telegram_register", "registration_profile"):
            self.assertRedirects(self.client.post(reverse(route), self.student), reverse("register"))
        self.assertContains(self.client.post(reverse("register"), {"email": self.personal}), "Введите адрес @mai.education")
        self.assertFalse(Membership.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_login_selects_method_from_email_on_server(self):
        response = self.client.post(reverse("login"), {"email": "reader@gmail.com"})
        self.assertContains(response, "Введите пароль или выберите вход по коду.")
        self.assertTrue(response.context["personal"])
        self.assertFalse(EmailCode.objects.exists())
        response = self.client.post(reverse("login"), {"email": self.mai.upper(), "use_code": "1"})
        self.assertRedirects(response, reverse("login_code"))
        self.assertEqual(mail.outbox[-1].to, [self.mai])

    def test_personal_password_and_mai_code_resume_same_member(self):
        member = self.verify_personal()
        self.client = Client()
        EmailCode.objects.update(created=timezone.now() - timedelta(minutes=2))
        self.client.post(reverse("register"), {"email": self.mai})
        self.assertRedirects(self.client.post(reverse("login_code"), {"code": latest_code()}), reverse("registration_profile"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertRedirects(self.client.post(reverse("registration_profile"), self.student), reverse("home"))
        profile = Profile.objects.get(member=member)
        self.assertEqual((profile.name, profile.study_year, profile.study_group), ("Анна Ли", 1, self.student["group"]))
        self.assertContains(self.client.get(reverse("directory")), self.student["group"])
        self.assertEqual(self.client.get(reverse("home")).context["sky"]["people"][0]["group"], self.student["group"])
        self.client.logout()
        self.assertRedirects(self.client.post(reverse("password_login"), {"email": self.personal.upper(), "password": self.password}),
                             reverse("home"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), member.user_id)

    def test_password_validation_throttle_and_recovery(self):
        member = self.verify_personal()
        self.client.post(reverse("registration_profile"), self.student)
        self.client.logout()
        for _ in range(8):
            self.assertContains(self.client.post(reverse("password_login"), {"email": self.personal, "password": "wrong"}),
                                "Неверная почта или пароль")
        self.assertContains(self.client.post(reverse("password_login"), {"email": self.personal, "password": self.password}),
                            "Слишком много попыток")
        for address in ("unknown@example.org", self.mai):
            self.client.post(reverse("reset_start"), {"email": address})
            self.assertEqual(len(mail.outbox), 2)
        self.client.post(reverse("reset_start"), {"email": self.personal})
        otp = latest_code()
        self.assertEqual(mail.outbox[-1].to, [self.personal])
        self.assertRedirects(self.client.post(reverse("reset_code"), {"code": otp}), reverse("reset_finish"))
        values = {"new_password1": "123", "new_password2": "123"}
        self.assertTrue(self.client.post(reverse("reset_finish"), values).context["form"].errors)
        new_password = "A replacement password from the test"
        self.assertRedirects(self.client.post(reverse("reset_finish"), {
            "new_password1": new_password, "new_password2": new_password,
        }), reverse("login"))
        member.user.refresh_from_db()
        self.assertTrue(member.user.check_password(new_password))
        self.assertFalse(member.user.check_password(self.password))
        self.assertRedirects(self.client.post(reverse("login"), {"email": self.personal, "password": new_password}), reverse("home"))

    def test_personal_validation_and_occupied_address(self):
        member = self.verify_mai()
        form = self.client.post(reverse("registration_method"), {"email": self.mai, "password": "123"}).context["form"]
        self.assertEqual(set(form.errors), {"email", "password"})
        other = Membership.objects.create(user=get_user_model().objects.create_user("other"), is_active=True)
        VerifiedEmail.objects.create(member=other, address=self.personal, kind="personal")
        self.client.post(reverse("registration_method"), {"email": self.personal, "password": self.password})
        self.assertEqual(len(mail.outbox), 1)
        self.assertContains(self.client.post(reverse("registration_email"), {"code": "123456"}), "Код неверен")
        member.refresh_from_db()
        self.assertEqual(member.registration_step, Membership.Step.METHOD)

    def test_replaced_personal_email_revokes_pending_recovery_and_password_login(self):
        member = self.verify_personal()
        self.client.post(reverse("registration_profile"), self.student)
        recovery = Client()
        recovery.post(reverse("reset_start"), {"email": self.personal})
        otp = latest_code()
        self.assertRedirects(recovery.post(reverse("reset_code"), {"code": otp}), reverse("reset_finish"))
        self.client.post(reverse("backup_start"), {"email": "new@example.org"})
        self.assertEqual(mail.outbox[-1].to, [self.personal])
        self.client.post(reverse("backup_reauth"), {"code": latest_code()})
        self.client.post(reverse("backup_code"), {"code": latest_code()})
        new_password = "replacement password for changed address"
        self.assertContains(recovery.post(reverse("reset_finish"), {
            "new_password1": new_password, "new_password2": new_password,
        }, follow=True), "Код неверен")
        self.assertContains(recovery.post(reverse("password_login"), {"email": self.personal, "password": self.password}),
                            "Неверная почта")
        self.assertRedirects(recovery.post(reverse("password_login"), {"email": "new@example.org", "password": self.password}),
                             reverse("home"))
        self.assertEqual(int(recovery.session["_auth_user_id"]), member.user_id)

    def test_course_validation_and_missing_group(self):
        member = self.verify_personal()
        page = reverse("registration_profile")
        for invalid in ({"course": "2"}, {"group": "М8О-999БВ-26"}, {"course": "5"}):
            self.assertTrue(self.client.post(page, {**self.student, **invalid}).context["form"].errors)
        self.assertFalse(Profile.objects.exists())
        self.client.post(page, {"report_missing": "1", "missing-course": "1", "missing-code": "М8О-199БВ-26"})
        self.assertContains(self.client.get(page), "Запрос на проверке")
        self.assertFalse(GroupDirectoryEntry.objects.filter(code="М8О-199БВ-26").exists())
        member.refresh_from_db()
        self.assertIn("М8О-199БВ-26", member.requested_group)
        self.assertEqual(member.registration_step, Membership.Step.PROFILE)

    def test_provider_failure_cancel_conflict_and_replay(self):
        member = self.verify_mai()
        other = Membership.objects.create(user=get_user_model().objects.create_user("other"), is_active=True)
        for provider in ("telegram", "github"):
            callback = reverse(provider + "_callback")
            state = self.start_oauth(provider, "register")
            self.assertRedirects(self.client.get(callback, {"state": state, "error": "access_denied"}), reverse("registration_method"))
            with patch("club.providers." + provider + "_identity", side_effect=TimeoutError()):
                self.assertRedirects(self.client.get(callback, {"state": self.start_oauth(provider, "register"), "code": "test"}),
                                     reverse("registration_method"))
            account = LinkedAccount.objects.create(member=other, provider=provider, external_id="123")
            state = self.start_oauth(provider, "register")
            with patch("club.providers." + provider + "_identity", return_value={"external_id": "123"}) as fetch:
                for _ in range(2):
                    self.assertRedirects(self.client.get(callback, {"code": "test", "state": state}), reverse("registration_method"))
                fetch.assert_called_once()
            account.refresh_from_db()
            self.assertEqual(account.member_id, other.pk)
        self.assertEqual(self.client.session["registration_member"], member.pk)
        self.assertFalse(member.linked_accounts.exists())

    def test_provider_login_uses_linked_id_and_enforces_account_status(self):
        member = Membership.objects.create(user=get_user_model().objects.create_user("student", email=self.mai), is_active=True)
        for provider in ("telegram", "github"):
            LinkedAccount.objects.create(member=member, provider=provider, external_id="known", username="student")
            for enabled, external_id in ((True, "unknown"), (False, "known"), (True, "known")):
                member.is_active = enabled
                member.save(update_fields=["is_active"])
                with patch("club.providers." + provider + "_identity", return_value={
                    "external_id": external_id, "username": "student", "details": {"name": "student", "email": self.mai},
                }):
                    state = self.start_oauth(provider, "login")
                    response = self.client.get(reverse(provider + "_callback"), {"code": "test", "state": state})
                if enabled and external_id == "known":
                    self.assertRedirects(response, reverse("complete_profile"))
                    self.assertEqual(int(self.client.session["_auth_user_id"]), member.user_id)
                    self.client.logout()
                else:
                    self.assertRedirects(response, reverse("login"))
                    self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(Membership.objects.count(), 1)

    def test_welcome_reads_current_links_once_on_map(self):
        member = self.verify_personal()
        self.client.post(reverse("registration_profile"), self.student)
        member.linked_accounts.create(provider="telegram", external_id="tg")
        self.client.get(reverse("directory"))
        welcome = self.client.get(reverse("home"))
        self.assertContains(welcome, "Добро пожаловать на карту!", count=1)
        self.assertEqual(welcome.context["welcome_services"], ["GitHub"])
        self.assertNotContains(self.client.get(reverse("home")), "Добро пожаловать на карту!")


@override_settings(QUEUE_EMAIL=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class InvitationTests(TestCase):
    address = "guest@example.org"
    invalid = "Приглашение больше не действует. Попросите администратора создать новое."

    def setUp(self):
        self.staff = get_user_model().objects.create_user("issuer", is_staff=True)
        self.invitation, self.token = RegistrationInvitation.create_link(self.staff)
        self.accept = reverse("invitation_accept")
        self.verify = reverse("invitation_code")

    def open(self, client=None):
        client = client or self.client
        self.assertRedirects(client.post(reverse("invitation_open"), {"token": self.token}), self.accept)

    def send_code(self):
        self.open()
        self.assertRedirects(self.client.post(self.accept, {"email": self.address.upper()}), self.verify)
        self.assertEqual(mail.outbox[-1].to, [self.address])
        return latest_code()

    def test_issue_view_copy_and_revoke_permissions(self):
        add = reverse("admin:club_registrationinvitation_add")
        listing = reverse("admin:club_registrationinvitation_changelist")
        viewer = get_user_model().objects.create_user("participant")
        Membership.objects.create(user=viewer, is_active=True)
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(add).url, reverse("admin:login") + "?next=" + add)
        self.client.force_login(self.staff)
        self.staff.user_permissions.add(Permission.objects.get(codename="view_registrationinvitation"))
        self.assertNotContains(self.client.get(listing), "Создать ссылку")
        self.assertEqual(self.client.post(add).status_code, 403)
        action = {"action": "revoke", "_selected_action": self.invitation.pk}
        self.client.post(listing, action)
        self.invitation.refresh_from_db()
        self.assertTrue(self.invitation.active)
        self.staff.user_permissions.add(Permission.objects.get(codename="manage_registration_invitation"))
        self.assertContains(self.client.get(listing), "Создать ссылку")
        page = self.client.post(add)
        url = urlsplit(page.context["link"])
        self.assertEqual((url.path, url.query), (reverse("invitation_open"), ""))
        self.assertContains(page, "Скопировать")
        self.assertIn("no-store", page.headers["Cache-Control"])
        new = RegistrationInvitation.objects.get(digest=RegistrationInvitation.token_digest(url.fragment))
        self.assertEqual(new.created_by, self.staff)
        self.assertAlmostEqual((new.expires_at - new.created_at).total_seconds(), 48 * 3600, delta=5)
        self.assertNotContains(self.client.get(listing), url.fragment)
        self.assertNotContains(self.client.get(reverse("admin:club_registrationinvitation_change", args=[new.pk])), new.digest)
        self.client.post(listing, action)
        self.invitation.refresh_from_db()
        self.assertIsNotNone(self.invitation.revoked_at)
        self.assertContains(self.client.get(listing), "Отозвано")

    def test_preview_session_and_closed_registration(self):
        path = reverse("invitation_open")
        self.assertEqual(self.client.head(path).status_code, 200)
        self.assertEqual(self.client.get(path, HTTP_USER_AGENT="TelegramBot").status_code, 200)
        self.assertContains(self.client.post(self.accept, {"email": self.address}), self.invalid, status_code=410)
        self.assertRedirects(self.client.post(path, {"token": "unknown"}), self.accept, target_status_code=410)
        self.assertFalse(EmailCode.objects.exists())
        self.open()
        self.assertContains(self.client.post(self.accept, {"email": "student@mai.education"}), "Укажите личную почту")
        self.assertNotIn(self.token, repr(dict(self.client.session)))
        code = self.send_code()
        other = Client()
        self.open(other)
        self.assertRedirects(other.post(self.verify, {"code": code}), self.accept)
        self.assertContains(Client().post(self.verify, {"code": code}), self.invalid, status_code=410)
        self.invitation.refresh_from_db()
        self.assertTrue(self.invitation.active)
        self.assertFalse(Membership.objects.exists())
        self.assertFalse(VerifiedEmail.objects.exists())

    def test_resume_after_expiry_complete_profile_and_return_by_same_email(self):
        code = self.send_code()
        self.assertRedirects(self.client.post(self.verify, {"code": code}), reverse("registration_profile"))
        member = Membership.objects.get()
        self.assertFalse(member.user.has_usable_password())
        self.assertEqual(list(member.emails.values_list("kind", "address")), [("personal", self.address)])
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.used_by, member)
        self.assertIsNotNone(self.invitation.used_at)
        self.assertRedirects(Client().post(reverse("invitation_open"), {"token": self.token}), self.accept, target_status_code=410)
        RegistrationInvitation.objects.update(expires_at=timezone.now() - timedelta(days=1))
        for expected in ("registration_profile", "home"):
            client = Client()
            EmailCode.objects.filter(purpose="login").update(created=timezone.now() - timedelta(minutes=2))
            self.assertRedirects(client.post(reverse("login"), {"email": self.address, "use_code": "1"}), reverse("login_code"))
            self.assertRedirects(client.post(reverse("login_code"), {"code": latest_code()}), reverse(expected))
            if expected == "registration_profile":
                self.assertNotIn("_auth_user_id", client.session)
                self.assertRedirects(client.post(reverse(expected), RegistrationTests.student), reverse("home"))
            self.assertEqual(int(client.session["_auth_user_id"]), member.user_id)
        self.assertEqual(member.profile.study_group, RegistrationTests.student["group"])

    @override_settings(QUEUE_EMAIL=True)
    def test_worker_delivers_invite_code_to_personal_address(self):
        self.open()
        self.assertRedirects(self.client.post(self.accept, {"email": self.address}), self.verify)
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(deliver_next())
        self.assertEqual(mail.outbox[0].to, [self.address])
        self.assertNotIn(self.token, mail.outbox[0].body)
        self.assertRedirects(self.client.post(self.verify, {"code": latest_code()}), reverse("registration_profile"))

    def test_personal_profile_requires_own_redeemed_invitation_and_active_member(self):
        member = Membership.objects.create(user=get_user_model().objects.create_user("pending"), is_active=True,
                                           registration_step=Membership.Step.PROFILE)
        member.emails.create(kind="personal", address=self.address)
        session = self.client.session
        session["registration_member"] = member.pk
        session.save()
        self.assertRedirects(self.client.post(reverse("registration_profile"), RegistrationTests.student), reverse("register"))
        RegistrationInvitation.objects.update(used_at=timezone.now(), used_by=member)
        self.assertContains(self.client.get(reverse("registration_profile")), "Имя и учебная группа")
        member.is_active = False
        member.save()
        self.assertRedirects(self.client.get(reverse("registration_profile")), reverse("register"))
        member.is_active = True
        member.save()
        member.emails.all().delete()
        self.assertRedirects(self.client.get(reverse("registration_profile")), reverse("register"))

    def test_wrong_code_attempts_resend_expiry_and_address_change(self):
        code = self.send_code()
        challenge = EmailCode.objects.get()
        wrong = f"{(int(code) + 1) % 1000000:06d}"
        for _ in range(5):
            self.assertContains(self.client.post(self.verify, {"code": wrong}), "Код неверен")
        self.assertContains(self.client.post(self.verify, {"code": code}), "Код неверен")
        challenge.refresh_from_db()
        self.assertEqual((challenge.attempts, challenge.digest), (5, ""))
        limited = self.client.post(self.verify, {"resend": 1}, follow=True)
        self.assertContains(limited, "Слишком много запросов")
        self.assertEqual(len(mail.outbox), 1)
        EmailCode.objects.update(created=timezone.now() - timedelta(minutes=2))
        self.assertRedirects(self.client.post(self.verify, {"resend": 1}), self.verify)
        self.assertEqual(len(mail.outbox), 2)
        EmailCode.objects.update(created=timezone.now() - LIFETIME)
        self.assertContains(self.client.post(self.verify, {"code": latest_code()}), "Код неверен")
        self.assertRedirects(self.client.post(self.verify, {"cancel": 1}), self.accept)
        self.assertRedirects(self.client.post(self.accept, {"email": "second@example.org"}), self.verify)
        self.assertRedirects(self.client.post(self.verify, {"code": latest_code()}), reverse("registration_profile"))
        self.assertEqual(VerifiedEmail.objects.get().address, "second@example.org")

    def test_revoked_or_expired_between_send_and_confirm(self):
        code = self.send_code()
        for field in ("revoked_at", "expires_at"):
            RegistrationInvitation.objects.update(revoked_at=None, expires_at=timezone.now() + timedelta(days=1))
            self.open()
            RegistrationInvitation.objects.update(**{field: timezone.now()})
            self.assertContains(self.client.post(self.verify, {"code": code}), self.invalid, status_code=410)
            self.assertRedirects(self.client.post(reverse("invitation_open"), {"token": self.token}), self.accept, target_status_code=410)
        self.assertFalse(Membership.objects.exists())

    def test_challenge_cannot_move_to_another_invitation_and_failed_write_rolls_back(self):
        code = self.send_code()
        key = self.client.session["invite_code"]
        second, _ = RegistrationInvitation.create_link(self.staff)
        with self.assertRaises(CodeError):
            redeem_invitation(second.pk, key, code)
        with patch.object(RegistrationInvitation, "save", side_effect=RuntimeError("test rollback")):
            with self.assertRaisesMessage(RuntimeError, "test rollback"):
                redeem_invitation(self.invitation.pk, key, code)
        self.assertFalse(Membership.objects.exists())
        self.assertFalse(VerifiedEmail.objects.exists())
        self.assertEqual(get_user_model().objects.count(), 1)
        self.invitation.refresh_from_db()
        self.assertTrue(self.invitation.active)
        self.assertRedirects(self.client.post(self.verify, {"code": code}), reverse("registration_profile"))

    def test_existing_email_goes_to_login_without_spending_invitation(self):
        member = Membership.objects.create(user=get_user_model().objects.create_user("existing"), is_active=True)
        member.emails.create(kind="personal", address=self.address)
        code = self.send_code()
        self.assertRedirects(self.client.post(self.verify, {"code": code}), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.invitation.refresh_from_db()
        self.assertTrue(self.invitation.active)
        self.assertEqual(VerifiedEmail.objects.get().member, member)
        self.assertEqual(Membership.objects.count(), 1)
        member.is_active = False
        member.save()
        EmailCode.objects.update(created=timezone.now() - timedelta(minutes=2))
        self.open()
        self.client.post(self.accept, {"email": self.address})
        self.assertEqual(len(mail.outbox), 1)
        self.assertContains(self.client.post(self.verify, {"code": code}), "Код неверен")
