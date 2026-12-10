import json
import logging
import os
import re
import runpy
from datetime import timedelta
from pathlib import Path
from smtplib import SMTPDataError
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from projects.models import TeamOpening
from .email_codes import LIFETIME, deliver_next
from .models import EmailCode, MailDelivery, Membership, Profile, Project
from .galaxies import BATCH


class ProductionMailSettingsTests(SimpleTestCase):
    def test_server_log_omits_query_values(self):
        logger = logging.getLogger("django.server")
        with self.assertLogs(logger) as logged:
            logger.info('"%s" %s %s', "GET /account/github/callback/?code=fixture&state=private HTTP/1.1", "302", "0")
        self.assertIn("GET /account/github/callback/ HTTP/1.1", logged.output[0])
        self.assertNotIn("fixture", logged.output[0])
        self.assertNotIn("private", logged.output[0])

    def test_synchronous_delivery_is_rejected(self):
        config = Path(__file__).resolve().parents[1] / "config" / "settings.py"
        environ = {"DJANGO_ENV": "production", "DJANGO_SECRET_KEY": "settings-test-only",
                   "DJANGO_ALLOWED_HOSTS": "club.example.invalid", "CLUB_DB_ENGINE": "sqlite"}
        with patch.dict(os.environ, environ, clear=True):
            self.assertTrue(runpy.run_path(str(config))["QUEUE_EMAIL"])
            os.environ["QUEUE_EMAIL"] = "0"
            with self.assertRaisesMessage(ImproperlyConfigured, "QUEUE_EMAIL=1"):
                runpy.run_path(str(config))


@override_settings(QUEUE_EMAIL=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MailWorkerTests(TestCase):
    address = "worker@mai.education"

    def request_code(self):
        return self.client.post(reverse("login"), {"email": self.address})

    def test_retry_after_timeout_and_login_in_requesting_session(self):
        with patch("club.email_codes.send_mail", side_effect=TimeoutError) as send:
            self.assertRedirects(self.request_code(), reverse("login_code"))
            self.assertFalse(Membership.objects.exists())
            send.assert_not_called()
            self.assertTrue(deliver_next())
            self.assertFalse(deliver_next())
        job = MailDelivery.objects.get()
        self.assertEqual(job.tries, 1)
        MailDelivery.objects.update(available_at=timezone.now())
        call_command("deliver_mail", once=True)
        self.assertFalse(MailDelivery.objects.exists())
        code = re.search(r"\b\d{6}\b", mail.outbox[0].body).group()
        self.client.post(reverse("login_code"), {"code": code})
        self.assertEqual(self.client.session["registration_member"], Membership.objects.get().pk)
        self.assertEqual(EmailCode.objects.get().digest, "")

    def test_reissue_expiry_and_ineligible_address(self):
        self.request_code()
        EmailCode.objects.update(created=timezone.now() - timedelta(minutes=2))
        self.request_code()
        self.client.post(reverse("login"), {"email": "unknown@example.org", "use_code": "1"})
        self.assertEqual(MailDelivery.objects.count(), 2)
        call_command("deliver_mail", once=True)
        self.assertEqual(len(mail.outbox), 1)
        EmailCode.objects.update(created=timezone.now() - LIFETIME)
        self.request_code()
        EmailCode.objects.update(created=timezone.now() - LIFETIME)
        call_command("deliver_mail", once=True)
        self.assertEqual(len(mail.outbox), 1)

    def test_permanent_failure_invalidates_only_failed_challenge(self):
        self.request_code()
        with patch("club.email_codes.send_mail", side_effect=SMTPDataError(550, b"rejected")):
            call_command("deliver_mail", once=True)
        self.assertEqual(EmailCode.objects.get().digest, "")
        self.assertFalse(MailDelivery.objects.exists())


class MapPageTests(TestCase):
    def test_map_matches_round_trip_unicode_and_markup(self):
        user = get_user_model().objects.create(username="reader")
        name = "Анна <МАИ> & команда"
        Profile.objects.create(member=Membership.objects.create(user=user, is_active=True), name=name, study_group="М8О-103БВ-26")
        self.client.force_login(user)
        result = self.client.get(reverse("home"), {"q": "Анна"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        source = re.search(r'<script id="map-matches" type="application/json">(.*?)</script>',
                           result.content.decode()).group(1)
        self.assertIn("Анна", source)
        self.assertNotIn("<", source)
        self.assertNotIn("&", source)
        self.assertEqual(json.loads(source)[0]["name"], name)

    def add_profiles(self, start, stop):
        for index in range(start, stop):
            user = get_user_model().objects.create(username=f"member-{index}")
            member = Membership.objects.create(user=user, is_active=True)
            profile = Profile.objects.create(member=member, name=f"Member {index:03}", study_group="М8О-103БВ-26")
            project = Project.objects.create(owner=profile, title=f"Project {index}")
            TeamOpening.objects.create(project=project, role="Engineer")

    def test_map_query_budget_and_filtering_across_pages(self):
        self.add_profiles(0, 12)
        self.client.force_login(get_user_model().objects.get(username="member-0"))
        with CaptureQueriesContext(connection) as small:
            self.client.get(reverse("home"))
        self.add_profiles(12, 125)
        with CaptureQueriesContext(connection) as large:
            page = self.client.get(reverse("home"), {"page": 4})
        self.assertEqual(len(small), len(large))
        self.assertLessEqual(len(large), 20)
        sky = page.context["sky"]
        self.assertEqual(len(sky["people"]), BATCH)
        self.assertEqual(sky["galaxies"][0]["clusters"][0]["count"], 125)
        self.assertNotContains(page, 'aria-label="Страницы участников"')
        self.assertNotIn("page=", page.context["people_query"])
        self.assertNotContains(page, 'Member 124')
        self.assertIsNotNone(sky["after"])
        for view in ("home", "directory"):
            names = []
            batch = 1
            while batch:
                fragment = self.client.get(reverse(view), {"batch": batch}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                names.extend(row["person"].name for row in fragment.context["matches"])
                next_batch = re.search(rb'data-next-batch="(\d+)"', fragment.content)
                batch = int(next_batch[1]) if next_batch else None
            self.assertEqual(names, [f"Member {n:03}" for n in range(125)])
            result = self.client.get(reverse(view), {"q": "member 124"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual([r["person"].name for r in result.context["matches"]], ["Member 124"])
            if view == "home":
                self.assertContains(result, 'id="map-matches"')
                self.assertEqual({p["name"] for p in result.context["people"]}, {"Member 124"})
