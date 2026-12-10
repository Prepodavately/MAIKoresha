from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import connections
from django.test import Client, SimpleTestCase, skipUnlessDBFeature
from django.urls import reverse

from club.models import Membership, Profile, Project


class ParallelSubmissionTests(SimpleTestCase):
    databases = {"default"}

    @skipUnlessDBFeature("has_select_for_update")
    def test_two_sessions_retry_one_form(self):
        user = get_user_model().objects.create_user("parallel-author")
        self.addCleanup(user.delete)
        author = Profile.objects.create(member=Membership.objects.create(user=user, is_active=True), name="Автор")
        data = {"submission_id": str(uuid4()), "title": "Семинар", "description": "Конспекты", "contribution": "Вёрстка"}
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(user)
            self.addCleanup(Session.objects.filter(session_key=client.session.session_key).delete)
        ready = Barrier(2)

        def submit(client):
            try:
                ready.wait(timeout=10)
                response = client.post(reverse("projects:new"), data)
                self.assertEqual(response.status_code, 302)
                return response.url
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(submit, clients)
        project = Project.objects.get(owner=author)
        self.assertEqual(first, reverse("projects:detail", args=[project.pk]))
        self.assertEqual(second, first)
        self.assertEqual(project.contributions.count(), 1)
