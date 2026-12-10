from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image

from club.models import CachedThumbnail, Membership, Profile, Project
from club.thumbnails import digest


class CoverTests(TestCase):
    @patch("projects.covers.GitHubCover.load")
    def test_second_reader_retries_while_first_reader_imports_cover(self, load):
        project = Project.objects.create(owner=self.author, title="Обложка", repository_url=self.fields["repository_url"])
        self.client.post(reverse("projects:refresh_cover", args=[project.pk]))
        url = project.cover_url
        member = Membership.objects.create(user=get_user_model().objects.create_user("reader"), is_active=True)
        reader = self.client_class()
        reader.force_login(member.user)

        def finish_import():
            # Interleave the second request after lease acquisition, before the first writes any bytes.
            self.assertContains(reader.get(reverse("projects:detail", args=[project.pk])), url)
            waiting = reader.get(url)
            self.assertEqual(waiting.status_code, 503)
            self.assertIn("Retry-After", waiting)
            self.assertIn("no-store", waiting["Cache-Control"])
            return self.png

        load.side_effect = finish_import
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(reader.get(url).content, self.png)
        load.assert_called_once()

    def setUp(self):
        member = Membership.objects.create(user=get_user_model().objects.create_user("author"), is_active=True)
        self.author = Profile.objects.create(member=member, name="Автор")
        self.client.force_login(member.user)
        output = BytesIO()
        Image.new("RGB", (400, 200), "blue").save(output, "PNG")
        self.png = output.getvalue()
        self.fields = {"title": "Проект", "description": "Описание", "contribution": "Вклад",
                       "repository_url": "https://github.com/example/project"}

    @patch("projects.covers.download")
    def test_fetch_on_image_request_cache_across_projects_and_manual_override(self, fetch):
        fetch.side_effect = [b'<meta property="og:image" content="https://repository-images.githubusercontent.com/1/banner">',
                             self.png]
        self.client.post(reverse("projects:new"), self.fields)
        project = Project.objects.get()
        repo_cover = project.cover_url
        self.assertContains(self.client.get(reverse("projects:detail", args=[project.pk])), repo_cover)
        fetch.assert_not_called()
        result = self.client.get(repo_cover)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(Image.open(BytesIO(result.content)).size, (640, 320))
        self.assertContains(self.client.get(reverse("projects:index")), repo_cover)
        self.client.post(reverse("projects:new"), self.fields)
        form = {**self.fields, "cover_file": SimpleUploadedFile("cover.png", self.png)}
        edit = reverse("projects:edit", args=[project.pk])
        self.client.post(edit, form)
        manual_cover = Project.objects.get(pk=project.pk).cover_url
        self.assertNotEqual(manual_cover, repo_cover)
        self.assertEqual(self.client.get(manual_cover).status_code, 200)
        self.assertEqual(self.client.get(repo_cover).status_code, 404)
        self.client.post(edit, {**self.fields, "remove_cover": "on"})
        self.assertEqual(Project.objects.get(pk=project.pk).cover_url, repo_cover)
        self.assertEqual(self.client.get(repo_cover).status_code, 200)
        self.assertEqual(fetch.call_count, 2)

    @patch("projects.covers.download")
    def test_private_or_unavailable_repository_saves_without_cover(self, fetch):
        for index, status in enumerate([404, 503]):
            repository = f"https://github.com/team/r{index}"
            fetch.side_effect = HTTPError(repository, status, "", {}, None)
            self.client.post(reverse("projects:new"), {**self.fields, "repository_url": repository})
            project = Project.objects.get(repository_url=repository)
            url = project.cover_url
            missing = self.client.get(url)
            self.assertEqual(missing.status_code, 404)
            self.assertIn("no-store", missing["Cache-Control"])
            self.assertEqual(self.client.head(url).status_code, 404)
            self.assertEqual(project.cover_url, "")
            self.assertNotContains(self.client.get(reverse("projects:index")), 'class="project-cover"')
            self.assertEqual(fetch.call_count, index + 1)

    @patch("projects.covers.download")
    def test_generated_card_is_replaced_by_readme_screenshot(self, fetch):
        project = Project.objects.create(owner=self.author, title="Red Wings", repository_url=self.fields["repository_url"])
        old_version = digest("github-preview-v2:" + project.repository)
        CachedThumbnail.objects.create(key=old_version, image=self.png)
        self.assertNotContains(self.client.get(reverse("projects:index")), 'class="project-cover"')
        self.assertEqual(self.client.get(reverse("projects:cover", args=[project.pk, old_version])).status_code, 404)
        fetch.side_effect = [
            b'<meta property="og:image" content="https://opengraph.githubassets.com/hash/example/project">',
            b'<h2>Demo</h2><img src="logo.png"><img alt="Map" src="../docs/map.png">',
            b'{"path":".github/README.md"}',
            self.png,
        ]
        self.client.post(reverse("projects:refresh_cover", args=[project.pk]))
        fetch.assert_not_called()
        self.assertEqual(self.client.get(project.cover_url).status_code, 200)
        self.assertEqual(fetch.call_args.args[0], "https://raw.githubusercontent.com/example/project/HEAD/docs/map.png")
        for _ in range(2):
            response = self.client.get(project.cover_url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(Image.open(BytesIO(response.content)).format, "WEBP")
        self.assertEqual(fetch.call_count, 4)

    @patch("projects.covers.download")
    def test_tree_skips_decorations_and_continues_after_deleted_file(self, fetch):
        fetch.side_effect = [
            b'', b'<h2>Preview</h2><img src="logo.png"><img alt="CI badge" src="ci.png">',
            b'{"tree":[{"type":"blob","mode":"100644","path":"screenshots/01.png"},'
            b'{"type":"blob","mode":"100644","path":"screenshots/icons2.png"},'
            b'{"type":"blob","mode":"100644","path":"assets/logo-cover.png"},'
            b'{"type":"blob","mode":"100644","path":"docs/cover.png"}]}',
            HTTPError("", 404, "", {}, None), self.png,
        ]
        self.client.post(reverse("projects:new"), self.fields)
        self.assertEqual(self.client.get(Project.objects.get().cover_url).status_code, 200)
        self.assertEqual([call.args[0].rsplit("/HEAD/", 1)[-1] for call in fetch.call_args_list[-2:]],
                         ["docs/cover.png", "screenshots/01.png"])
        self.assertTrue(Project.objects.get().cover_url)

    @patch("projects.covers.download")
    def test_only_decorations_leave_no_cover_block(self, fetch):
        fetch.side_effect = [b'', b'<h2>Screenshots</h2><img src="logo.png">',
                             b'{"tree":[{"type":"blob","mode":"100644","path":"docs/logo.png"}]}']
        self.client.post(reverse("projects:new"), self.fields)
        self.assertEqual(self.client.get(Project.objects.get().cover_url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("projects:index")), 'class="project-cover"')
        self.assertEqual(fetch.call_count, 3)

    @patch("projects.covers.download")
    def test_gitlab_subgroup_uses_public_project_photo(self, fetch):
        fetch.side_effect = [b'{"visibility":"public","avatar_url":"https://gitlab.com/uploads/project/avatar/1/a.png"}',
                             self.png]
        self.client.post(reverse("projects:new"), {**self.fields, "repository_url": "https://gitlab.com/team/lab/map.git"})
        project = Project.objects.get()
        self.assertEqual(self.client.get(project.cover_url).status_code, 200)
        self.assertEqual(fetch.call_args_list[0].args[0], "https://gitlab.com/api/v4/projects/team%2Flab%2Fmap")

    @patch("projects.covers.download")
    def test_refresh_revalidates_current_bytes_and_checks_visibility_before_loading(self, fetch):
        project = Project.objects.create(owner=self.author, title="Проверка", repository_url=self.fields["repository_url"])
        refresh = reverse("projects:refresh_cover", args=[project.pk])
        banner = b'<meta property="og:image" content="https://repository-images.githubusercontent.com/1/banner">'
        other = BytesIO()
        Image.new("RGB", (400, 200), "red").save(other, "PNG")
        fetch.side_effect = [banner, self.png, banner, other.getvalue()]
        self.client.post(refresh)
        url = project.cover_url
        first = self.client.get(url)
        self.client.post(refresh)
        conditional = {"HTTP_IF_NONE_MATCH": first["ETag"]}
        self.client.logout()
        self.assertEqual(self.client.get(url, **conditional).status_code, 302)
        self.assertEqual(fetch.call_count, 2)
        self.client.force_login(self.author.member.user)
        second = self.client.get(url, **conditional)
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(first["ETag"], second["ETag"])
        self.assertEqual(self.client.get(url, HTTP_IF_NONE_MATCH=second["ETag"]).status_code, 304)
        self.assertEqual(fetch.call_count, 4)

    def test_manual_cover_revalidation_does_not_read_image_or_outlive_visibility(self):
        project = Project.objects.create(owner=self.author, title="Проверка")
        self.client.post(reverse("projects:edit", args=[project.pk]), {
            **self.fields, "cover_file": SimpleUploadedFile("cover.png", self.png)})
        url = Project.objects.get(pk=project.pk).cover_url
        response = self.client.get(url)
        conditional = {"HTTP_IF_NONE_MATCH": response["ETag"]}
        with CaptureQueriesContext(connection) as queries:
            hit = self.client.get(url, **conditional)
        self.assertEqual(hit.status_code, 304)
        self.assertIn("private", hit["Cache-Control"])
        self.assertIn("Cookie", hit["Vary"])
        self.assertFalse(any('"projects_projectcover"."image"' in query["sql"] for query in queries))
        viewer = Membership.objects.create(user=get_user_model().objects.create_user("reader"), is_active=True)
        self.client.force_login(viewer.user)
        self.author.member.is_active = False
        self.author.member.save(update_fields=["is_active"])
        self.assertEqual(self.client.get(url, **conditional).status_code, 404)
