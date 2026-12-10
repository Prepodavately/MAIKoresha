from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from club.models import Contribution, Membership, Profile, Project, Skill
from .models import TeamOpening
from .search import PAGE_SIZE


class ProjectsTests(TestCase):
    def setUp(self):
        self.author = get_user_model().objects.create_user("author")
        self.owner = Profile.objects.create(member=Membership.objects.create(user=self.author, is_active=True, show_telegram=True), name="Автор",
                                            telegram_username="club_author", study_group="М8О-103БВ-26")
        self.reader = get_user_model().objects.create_user("reader")
        self.peer = Profile.objects.create(member=Membership.objects.create(user=self.reader, is_active=True), name="Коллега", study_group="М8О-102БВ-26")
        self.client.force_login(self.author)

    def test_suspension_before_contributor_save_preserves_the_project(self):
        from .editor import save_project

        project = Project.objects.create(owner=self.owner, title="Семинар")
        credit = Contribution.objects.create(profile=self.peer, project=project, text="План")
        self.client.force_login(self.reader)

        def finish_after_suspension(*args):
            Membership.objects.filter(pk=self.peer.member_id).update(is_active=False)
            return save_project(*args)

        with patch("projects.editor.save_project", side_effect=finish_after_suspension):
            result = self.client.post(reverse("projects:edit", args=[project.pk]), {
                "title": "Новая версия", "description": "Слайды", "contribution": "Проверка",
            })
        self.assertEqual(result.status_code, 404)
        project.refresh_from_db()
        credit.refresh_from_db()
        self.assertEqual((project.title, credit.text), ("Семинар", "План"))

    def test_creation_retry_keeps_one_project_and_one_team(self):
        create = reverse("projects:new")
        key = self.client.get(create).context["form"]["submission_id"].value()
        data = {"submission_id": str(key), "title": "Семинар", "description": "Конспекты",
                "contribution": "Вёрстка", "contributors-TOTAL_FORMS": 1, "contributors-INITIAL_FORMS": 0,
                "contributors-0-profile": self.peer.pk, "contributors-0-role": "Редактор",
                "contributors-0-text": "Вычитка", "openings-TOTAL_FORMS": 1, "openings-INITIAL_FORMS": 0,
                "openings-0-role": "Дизайнер"}
        with patch("projects.editor.save_images", side_effect=RuntimeError("test transaction")):
            with self.assertRaises(RuntimeError):
                self.client.post(create, data)
        self.assertFalse(Project.objects.exists())
        first = self.client.post(create, data)
        project = Project.objects.get(owner=self.owner)
        self.assertRedirects(first, reverse("projects:detail", args=[project.pk]))
        self.assertRedirects(self.client.post(create, data), first.url)
        self.assertEqual(Project.objects.count(), 1)
        self.assertEqual(project.contributions.count(), 2)
        self.assertEqual(project.openings.count(), 1)
        self.client.force_login(self.reader)
        self.client.post(reverse("add_project"), {**data, "contributors-TOTAL_FORMS": 0})
        self.assertEqual(Project.objects.filter(owner=self.peer).count(), 1)

    def test_storefront_collections_keep_legacy_projects_in_catalog(self):
        recent = Project.objects.create(owner=self.owner, title="Новая карта", description="Описание новой карты")
        old = Project.objects.create(owner=self.owner, title="Старая карта", created_at=timezone.now() - timedelta(days=8))
        legacy = Project.objects.create(owner=self.peer, title="Портал", created_at=None)
        TeamOpening.objects.create(project=old, role="Дизайнер")
        TeamOpening.objects.create(project=legacy, role="Стажёр", closed=True)
        url = reverse("projects:index")

        catalog = self.client.get(url)
        self.assertEqual(catalog.context["projects"], [recent, old, legacy])
        self.assertContains(catalog, "В центре внимания")
        self.assertNotContains(catalog, recent.description)
        self.assertNotContains(catalog, "Дизайнер")
        self.assertContains(self.client.get(reverse("projects:detail", args=[old.pk])), "Дизайнер")

        recruiting = self.client.get(url, {"collection": "recruiting", "q": "дизайнер"})
        self.assertEqual(recruiting.context["projects"], [old])
        self.assertContains(recruiting, 'name="collection" value="recruiting"')
        weekly = self.client.get(url, {"collection": "recent", "q": "карта"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(weekly.context["projects"], [recent])

    def test_gallery_pages_keep_order_filters_and_visibility(self):
        projects = Project.objects.bulk_create(
            [Project(owner=self.owner, title=f"Карта {i}") for i in range(PAGE_SIZE + 3)]
        )
        older_skill = Skill.objects.get(slug="react")
        projects[0].technologies.add(older_skill)
        Project.objects.create(owner=self.owner, title="Другое название")
        hidden = Project.objects.create(owner=self.peer, title="Карта скрыта")
        self.peer.member.is_active = False
        self.peer.member.save()
        url = reverse("projects:index")
        first = self.client.get(url, {"q": "КАрТа"})
        self.assertEqual(first.context["project_count"], len(projects))
        self.assertEqual(first.context["projects"], projects[::-1][:PAGE_SIZE])
        self.assertContains(first, 'value="react"')
        self.assertNotContains(first, hidden.title)
        # A new row arriving before the cursor must not repeat or skip an older project.
        Project.objects.create(owner=self.owner, title="Карта новая")
        following = self.client.get(url + "?" + first.context["next_query"], HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(following.context["projects"], projects[::-1][PAGE_SIZE:])
        self.assertNotContains(following, "data-more-projects")
        # BigAutoField can also issue 19-digit cursors.
        high_id = 10 ** 18
        Project.objects.create(pk=high_id, owner=self.owner, title="Карта")
        before_high = self.client.get(url, {"q": "КАрТа", "before": high_id})
        self.assertNotIn(high_id, [p.pk for p in before_high.context["projects"]])

    def test_featured_projects_can_come_from_beyond_the_first_catalog_page(self):
        projects = [Project.objects.create(owner=self.owner, title=f"Проект {i}") for i in range(3)]
        Project.objects.create(owner=self.peer, title="Скрытый проект")
        self.peer.member.is_active = False
        self.peer.member.save(update_fields=["is_active"])
        url = reverse("projects:index")
        with patch("projects.search.PAGE_SIZE", 1):
            catalog = self.client.get(url)
        self.assertEqual(catalog.context["projects"], [projects[-1]])
        self.assertCountEqual([project for project, _ in catalog.context["featured_projects"]], projects)
        self.assertContains(catalog, 'class="spotlight-card"', count=3)
        self.assertNotContains(catalog, "Скрытый проект")
        self.assertNotContains(self.client.get(url, {"collection": "recent"}), 'id="project-spotlight"')

    def test_gallery_sort_and_recruitment_mark_across_pages(self):
        now = timezone.now()
        atlas = Project.objects.create(owner=self.owner, title="атлас", created_at=now - timedelta(days=3))
        star = Project.objects.create(owner=self.owner, title="Звезда", created_at=now)
        height = Project.objects.create(owner=self.owner, title="Высота", created_at=now - timedelta(days=1))
        legacy = Project.objects.create(owner=self.owner, title="Горизонт", created_at=None)
        copy = Project.objects.create(owner=self.owner, title="АТЛАС", created_at=height.created_at)
        TeamOpening.objects.create(project=height, role="Дизайнер")
        TeamOpening.objects.create(project=copy, role="Тестировщик")
        TeamOpening.objects.create(project=legacy, role="Разработчик", closed=True)
        url = reverse("projects:index")
        cases = {
            "date": [star, copy, height, atlas, legacy],
            "title": [atlas, copy, height, legacy, star],
            "recruiting": [copy, height, star, atlas, legacy],
        }
        with patch("projects.search.PAGE_SIZE", 2):
            for sort, expected in cases.items():
                with self.subTest(sort=sort):
                    response = self.client.get(url, {"sort": sort})
                    self.assertFalse(response.context["search_open"])
                    projects = list(response.context["projects"])
                    while response.context["next_query"]:
                        response = self.client.get(url + "?" + response.context["next_query"],
                                                   HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                        projects.extend(response.context["projects"])
                    self.assertEqual(projects, expected)

        catalog = self.client.get(url, {"sort": "recruiting"})
        self.assertContains(catalog, 'class="project-recruiting-mark"', count=2)
        self.assertContains(catalog, 'value="recruiting" selected')
        self.assertContains(catalog, 'href="/projects/?search=1&amp;sort=recruiting"')

    def test_project_detail_shows_github_button_without_duplicate_repository_links(self):
        github = "https://github.com/example/project"
        project = Project.objects.create(owner=self.owner, title="Портал", repository_url=github, result_url=github + ".git")
        url = reverse("projects:detail", args=[project.pk])
        detail = self.client.get(url)
        self.assertContains(detail, f'href="{github}" target="_blank" rel="noopener noreferrer">Перейти на GitHub</a>')
        self.assertNotContains(detail, "Открыть работу")
        self.assertNotContains(detail, "Открыть репозиторий")

        Project.objects.filter(pk=project.pk).update(repository_url="", result_url=github)
        self.assertContains(self.client.get(url), "Перейти на GitHub")

        Project.objects.filter(pk=project.pk).update(repository_url=github, result_url="https://example.com/demo")
        detail = self.client.get(url)
        self.assertContains(detail, "Перейти на GitHub")
        self.assertContains(detail, "Открыть работу")

        Project.objects.filter(pk=project.pk).update(repository_url="https://gitlab.com/example/project")
        detail = self.client.get(url)
        self.assertNotContains(detail, "Перейти на GitHub")
        self.assertContains(detail, "Открыть репозиторий")

    def test_wizard_previews_render_site_layout_without_saving_a_project(self):
        create = self.client.get(reverse("projects:new"))
        for mode, marker, formats in (
            ("catalog", 'class="storefront-tabs"', ["spotlight_file", "cover_file"]),
            ("detail", 'class="project-sheet liquid"', ["detail_file"]),
        ):
            url = reverse("projects:creation_preview", args=[mode])
            self.assertContains(create, f'data-src="{url}"')
            preview = self.client.get(url)
            self.assertEqual(preview.headers["X-Frame-Options"], "SAMEORIGIN")
            self.assertContains(preview, 'class="mast"')
            self.assertContains(preview, marker)
            for field in formats:
                self.assertContains(preview, f'data-photo-slot="{field}"')
        self.assertFalse(Project.objects.exists())

    def test_create_wizard_saves_team_recruitment_and_three_image_formats(self):
        create = reverse("projects:new")
        self.assertContains(self.client.get(create), 'data-step="review"')
        image = BytesIO()
        Image.new("RGB", (240, 160), "blue").save(image, "PNG")
        fields = {
            "title": "Атлас", "description": "Карта", "owner_role": "Дизайнер", "contribution": "Макеты",
            "contributors-TOTAL_FORMS": 2, "contributors-INITIAL_FORMS": 0,
            "contributors-0-profile": self.peer.pk, "contributors-0-role": "Разработчик",
            "contributors-0-text": "Сделал поиск",
            "contributors-1-profile": self.peer.pk, "contributors-1-DELETE": "on",
            "openings-TOTAL_FORMS": 1, "openings-INITIAL_FORMS": 0, "openings-0-role": "Тестировщик",
        }
        rejected = self.client.post(create, {**fields, "contributors-0-text": ""})
        self.assertEqual(rejected.status_code, 200)
        self.assertTrue(rejected.context["contributors"].forms[0].errors["text"])
        self.assertFalse(Project.objects.exists())

        response = self.client.post(create, {
            **fields,
            "cover_file": SimpleUploadedFile("cover.png", image.getvalue()),
            "detail_file": SimpleUploadedFile("detail.png", image.getvalue()),
            "spotlight_file": SimpleUploadedFile("banner.png", image.getvalue()),
        })
        project = Project.objects.get()
        self.assertRedirects(response, reverse("projects:detail", args=[project.pk]))
        self.assertEqual(set(project.contributions.values_list("profile", "role", "text")), {
            (self.owner.pk, "Дизайнер", "Макеты"), (self.peer.pk, "Разработчик", "Сделал поиск"),
        })
        self.assertEqual(project.openings.get().role, "Тестировщик")
        banner = reverse("projects:spotlight_image", args=[project.pk, project.spotlight.digest])
        self.assertContains(self.client.get(reverse("projects:index")), banner)
        page_image = reverse("projects:detail_image", args=[project.pk, project.detail_image.digest])
        detail = self.client.get(reverse("projects:detail", args=[project.pk]))
        self.assertContains(detail, page_image)
        self.assertNotContains(detail, project.cover_url)
        for url, size in [(project.cover_url, (640, 640)), (page_image, (960, 480)), (banner, (1536, 432))]:
            with Image.open(BytesIO(self.client.get(url).content)) as uploaded:
                self.assertEqual(uploaded.size, size)

    def test_owner_loads_team_choices_when_opened(self):
        project = Project.objects.create(owner=self.owner, title="Team")
        url = reverse("projects:detail", args=[project.pk])
        self.assertNotContains(self.client.get(url), 'id="id_profile"')
        self.assertContains(self.client.get(url, {"team": "1"}), 'id="id_profile"')
        fragment = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        form = self.client.get(url, {"team": "1"}, **fragment)
        self.assertNotContains(form, "<nav")
        self.assertContains(form, f'value="{self.peer.pk}"')
        self.peer.member.is_active = False
        self.peer.member.save()
        self.assertNotContains(self.client.get(url, {"team": "1"}, **fragment), f'value="{self.peer.pk}"')
        self.peer.member.is_active = True
        self.peer.member.save()
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(url, {"team": "1"}, **fragment).status_code, 404)

    def test_search_combines_text_stack_and_open_roles(self):
        python = Skill.objects.get(slug="python")
        react = Skill.objects.get(slug="react")
        self.owner.study_group = "М8О-103БВ-26"
        self.owner.save()
        atlas = Project.objects.create(owner=self.owner, title="Атлас", description="Карта кампуса")
        atlas.technologies.add(python)
        TeamOpening.objects.create(project=atlas, role="Дизайнер").skills.add(react)
        legacy = Project.objects.create(owner=self.peer, title="Календарь")
        TeamOpening.objects.create(project=legacy, role="Фронтенд").skills.add(react)
        archive = Project.objects.create(owner=self.peer, title="Архив")
        archive.technologies.add(python)
        TeamOpening.objects.create(project=archive, role="Стажёр", closed=True).skills.add(react)
        url = reverse("projects:index")
        cases = [
            ({"q": "АТЛ КАМП PYTHON ДизАЙ автор 103БВ"}, [atlas]),
            ({"q": "react"}, [legacy, atlas]),
            ({"skill": ["python", "react"]}, [atlas]),
            ({"skill": "python"}, [archive, atlas]),
            ({"skill": "python", "recruiting": "1"}, [atlas]),
            ({"q": "стажёр"}, []),
        ]
        for params, expected in cases:
            with self.subTest(params=params):
                self.assertEqual(self.client.get(url, params).context["projects"], expected)
        fragment = self.client.get(url, {"q": "несуществующий"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertContains(fragment, 'data-result-count="0"')
        self.assertContains(fragment, "Проекты не найдены")
        self.assertNotContains(fragment, "<nav")
        self.assertIn("X-Requested-With", fragment.headers["Vary"])

    def test_search_scope_and_header_follow_the_product(self):
        owned = Project.objects.create(owner=self.owner, title="Карта корпуса")
        joined = Project.objects.create(owner=self.peer, title="Карта кампуса")
        Contribution.objects.create(project=joined, profile=self.owner, text="Интерфейс")
        outside = Project.objects.create(owner=self.peer, title="Карта города")
        mine = reverse("projects:mine")
        gallery = reverse("projects:index")
        for url, target in [(mine, mine), (gallery, gallery), (reverse("projects:detail", args=[owned.pk]), gallery),
                            (reverse("projects:new"), gallery)]:
            self.assertContains(self.client.get(url), f'href="{target}?search=1" aria-label="Поиск проектов"')
        self.assertContains(self.client.get(reverse("home")), 'aria-label="Поиск участников"')
        results = self.client.get(mine, {"search": "1", "q": "карта"})
        self.assertEqual(results.context["projects"], [joined, owned])
        self.assertContains(results, f'href="{gallery}?search=1&amp;q=')
        self.assertEqual(self.client.get(gallery, {"q": "карта"}).context["projects"], [outside, joined, owned])
        self.peer.member.is_active = False
        self.peer.member.save()
        self.assertEqual(self.client.get(gallery, {"q": "карта"}).context["projects"], [owned])

    def test_project_stack_can_be_saved_and_cleared(self):
        skill = Skill.objects.get(slug="react")
        fields = {"title": "Портал", "description": "Студенческий клуб", "contribution": "Интерфейс"}
        self.client.post(reverse("projects:new"), {**fields, "technologies": [skill.pk]})
        project = Project.objects.get()
        self.assertEqual(list(project.technologies.all()), [skill])
        self.assertContains(self.client.get(reverse("projects:detail", args=[project.pk])), skill.name)
        edit = reverse("projects:edit", args=[project.pk])
        self.client.post(edit, fields)
        self.assertEqual(list(project.technologies.all()), [skill])
        self.client.post(edit, {**fields, "technologies_present": "1"})
        self.assertFalse(project.technologies.exists())

    def test_role_cards_open_addressed_telegram_draft_without_registering_interest(self):
        skill = Skill.objects.get(slug="react")
        fields = {"title": "Новый проект", "description": "Собираем команду", "contribution": "Проектирование",
                  "openings-TOTAL_FORMS": "2", "openings-INITIAL_FORMS": "0", "openings-0-role": "Фронтенд",
                  "openings-0-skills": [skill.pk], "openings-1-role": "Дизайнер"}
        self.client.post(reverse("projects:new"), {**fields, "openings-0-role": ""})
        self.assertFalse(Project.objects.exists())
        self.client.post(reverse("projects:new"), fields)
        project = Project.objects.get()
        role = project.openings.get(role="Фронтенд")
        self.assertEqual(project.openings.count(), 2)
        self.assertEqual(list(role.skills.all()), [skill])
        url = reverse("projects:telegram_draft", args=[role.pk])
        detail = reverse("projects:detail", args=[project.pk])
        self.assertRedirects(self.client.get(url), detail)
        self.client.force_login(self.reader)
        self.peer.skills.add(skill)
        for route in ("projects:index", "directory", "projects:notices"):
            self.assertContains(self.client.get(reverse(route)), url)
        self.assertNotContains(self.client.get(reverse("home")), url)
        self.assertIn(url, self.client.get(reverse("star_card", args=[self.owner.pk])).json()["html"])
        self.assertContains(self.client.get(detail), url)
        for _ in range(2):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            target = urlsplit(response.url)
            self.assertEqual((target.scheme, target.netloc, target.path), ("https", "t.me", "/club_author"))
            draft = parse_qs(target.query)["text"][0]
            self.assertIn(f"«{project.title}»", draft)
            self.assertIn(f"«{role.role}»", draft)
            self.assertIn(f"Могу взять задачи, где пригодятся {skill.name}.", draft)
            self.assertIn("http://testserver" + reverse("person", args=[self.peer.pk]), draft)
        self.assertFalse(Contribution.objects.filter(project=project, profile=self.peer).exists())
        self.assertEqual(self.client.post(url).status_code, 405)
        self.assertContains(self.client.get(reverse("projects:notices")), role.role)
        self.client.force_login(self.author)
        other = project.openings.get(role="Дизайнер")
        self.client.post(reverse("projects:edit", args=[project.pk]), {
            **fields, "openings-INITIAL_FORMS": "2", "openings-0-id": role.pk, "openings-1-id": other.pk, "openings-0-closed": "on",
        })
        self.client.force_login(self.reader)
        self.assertRedirects(self.client.get(url), detail)
        self.assertNotContains(self.client.get(detail), url)

    def test_editing_a_project_only_changes_its_own_openings(self):
        mine = Project.objects.create(owner=self.owner, title="Наш проект")
        other = Project.objects.create(owner=self.peer, title="Проект коллеги")
        first = TeamOpening.objects.create(project=mine, role="Дизайнер")
        second = TeamOpening.objects.create(project=other, role="Аналитик")
        fields = {"title": mine.title, "description": "Команда", "contribution": "Планирование",
                  "openings-TOTAL_FORMS": "1", "openings-INITIAL_FORMS": "1",
                  "openings-0-role": "Редактор", "openings-0-closed": "on"}
        self.client.post(reverse("projects:edit", args=[mine.pk]), {**fields, "openings-0-id": second.pk})
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.role, first.closed), ("Дизайнер", False))
        self.assertEqual((second.project_id, second.role, second.closed), (other.pk, "Аналитик", False))
        self.assertEqual(TeamOpening.objects.count(), 2)

    def test_contact_respects_author_visibility_and_uses_verified_account(self):
        project = Project.objects.create(owner=self.owner, title="Сайт & карта #1")
        opening = TeamOpening.objects.create(project=project, role="R&D / C++")
        url = reverse("projects:telegram_draft", args=[opening.pk])
        detail = reverse("projects:detail", args=[project.pk])
        linked = self.owner.member.linked_accounts.create(provider="telegram", external_id="66", url="https://t.me/confirmed")
        self.client.force_login(self.reader)
        with override_settings(CLUB_PUBLIC_URL="https://club.example"):
            target = urlsplit(self.client.get(url).url)
        self.assertEqual(target.path, "/confirmed")
        draft = parse_qs(target.query)["text"][0]
        self.assertIn("R&D / C++", draft)
        self.assertIn("Сайт & карта #1", draft)
        self.assertIn("https://club.example" + reverse("person", args=[self.peer.pk]), draft)
        self.owner.member.show_telegram = False
        self.owner.member.save()
        self.assertRedirects(self.client.get(url), detail)
        self.assertNotContains(self.client.get(detail), url)
        self.owner.member.show_telegram = True
        self.owner.member.save()
        linked.url = ""
        linked.save()
        self.assertRedirects(self.client.get(url), detail)
        self.assertNotContains(self.client.get(detail), url)

    def test_creating_first_profile_resumes_same_draft(self):
        user = get_user_model().objects.create_user("new")
        member = Membership.objects.create(user=user, is_active=True)
        project = Project.objects.create(owner=self.owner, title="Карта")
        opening = TeamOpening.objects.create(project=project, role="Дизайнер")
        self.client.force_login(user)
        url = reverse("projects:telegram_draft", args=[opening.pk])
        edit = self.client.get(url).url
        self.assertEqual(edit, reverse("edit_profile") + f"?telegram_role={opening.pk}")
        response = self.client.post(edit, {"name": "Имя", "study_group": "М8О-103БВ-26", "skills": [Skill.objects.first().pk]})
        self.assertEqual(response.url, url)
        draft = parse_qs(urlsplit(self.client.get(url).url).query)["text"][0]
        self.assertIn("http://testserver" + reverse("person", args=[member.profile.pk]), draft)

    def test_notice_preferences_and_active_owner(self):
        project = Project.objects.create(owner=self.owner, title="Календарь")
        opening = TeamOpening.objects.create(project=project, role="Разработчик")
        skill = Skill.objects.get(slug="python")
        opening.skills.add(skill)
        feed = reverse("projects:notices")
        self.assertNotContains(self.client.get(feed), opening.role)
        self.client.force_login(self.reader)
        self.assertContains(self.client.get(feed), opening.role)
        self.client.post(reverse("project_alerts"), {"project_alerts": "match"})
        self.assertNotContains(self.client.get(feed), opening.role)
        self.peer.skills.add(skill)
        self.assertContains(self.client.get(feed), opening.role)
        self.client.post(reverse("project_alerts"), {"project_alerts": "off"})
        self.assertNotContains(self.client.get(feed), opening.role)
        self.client.post(reverse("project_alerts"), {"project_alerts": "all"})
        self.owner.member.is_active = False
        self.owner.member.save()
        self.assertNotContains(self.client.get(feed), opening.role)
        self.assertEqual(self.client.get(reverse("projects:telegram_draft", args=[opening.pk])).status_code, 404)

    def test_bell_acknowledges_only_the_opened_snapshot(self):
        project = Project.objects.create(owner=self.owner, title="Портал")
        first = TeamOpening.objects.create(project=project, role="Дизайнер")
        self.client.force_login(self.reader)
        feed = reverse("projects:notices")
        for route in ("home", "directory", "projects:index", "account"):
            page = self.client.get(reverse(route))
            self.assertContains(page, 'data-unread="1"')
            header = page.content.decode().split("</header>", 1)[0]
            self.assertLess(header.index('id="club-search"'), header.index('id="notification-bell"'))
            self.assertLess(header.index('id="notification-bell"'), header.index('class="account-trigger'))
        second = TeamOpening.objects.create(project=project, role="Аналитик")
        def acknowledge(through):
            return self.client.post(feed, {"through": through}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(acknowledge(first.pk).status_code, 204)
        self.assertContains(self.client.get(feed), 'data-unread="1"')
        self.assertEqual(acknowledge(second.pk).status_code, 204)
        self.assertEqual(acknowledge(first.pk).status_code, 204)
        page = self.client.get(reverse("projects:index"))
        self.assertContains(page, 'class="notification-badge" hidden')
        self.assertContains(self.client.get(feed), second.role)
        self.assertEqual(acknowledge("bad").status_code, 400)
        self.assertEqual(self.owner.member.last_seen_opening_id, 0)
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("login")), 'id="notification-bell"')

    def test_only_owner_can_add_teammate_after_a_conversation(self):
        project = Project.objects.create(owner=self.owner, title="Карта МАИ")
        opening = TeamOpening.objects.create(project=project, role="Дизайнер")
        self.client.force_login(self.reader)
        self.client.get(reverse("projects:telegram_draft", args=[opening.pk]))
        url = reverse("projects:add_member", args=[project.pk])
        fields = {"profile": self.peer.pk, "role": "Дизайнер"}
        profile = reverse("person", args=[self.peer.pk])
        self.assertNotContains(self.client.get(profile), "В команде проекта")
        self.assertEqual(self.client.post(url, fields).status_code, 404)
        self.client.force_login(self.author)
        self.assertEqual(self.client.get(url).status_code, 405)
        for _ in range(2):
            self.assertRedirects(self.client.post(url, fields), reverse("projects:detail", args=[project.pk]))
        self.assertEqual(Contribution.objects.get(project=project, profile=self.peer).role, "Дизайнер")
        self.assertContains(self.client.get(profile), "В команде проекта")
        self.client.force_login(self.reader)
        self.assertContains(self.client.get(reverse("projects:mine")), project.title)
        self.owner.member.is_active = False
        self.owner.member.save()
        self.assertNotContains(self.client.get(profile), "В команде проекта")

    def test_publish_from_projects_and_read_from_club(self):
        fields = {"title": "Атлас", "description": "Карта кампуса", "result_url": "https://example.org/atlas", "contribution": "Дизайн карты"}
        result = self.client.post(reverse("projects:new"), fields)
        project = Project.objects.get()
        self.assertRedirects(result, reverse("projects:detail", args=[project.pk]))
        self.assertContains(self.client.get(reverse("person", args=[self.owner.pk])), fields["contribution"])
        self.assertContains(self.client.get(reverse("projects:index")), project.title)
        self.assertContains(self.client.get(reverse("projects:mine")), project.title)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(reverse("projects:mine")), project.title)
        edit = reverse("projects:edit", args=[project.pk])
        self.assertEqual(self.client.post(edit, fields).status_code, 404)
        credit = Contribution.objects.create(project=project, profile=self.peer, text="Вёрстка")
        self.assertContains(self.client.get(reverse("projects:mine")), f'href="{edit}"')
        self.assertContains(self.client.get(edit), credit.text)
        self.assertNotContains(self.client.get(edit), 'name="openings-TOTAL_FORMS"')
        self.assertEqual(self.client.post(edit, {**fields, "openings-TOTAL_FORMS": "1"}).status_code, 403)
        self.assertRedirects(self.client.post(edit, {**fields, "title": "Атлас МАИ", "contribution": "Вёрстка карты"}),
                             reverse("projects:detail", args=[project.pk]))
        project.refresh_from_db()
        self.assertEqual((project.owner, project.title), (self.owner, "Атлас МАИ"))
        self.assertEqual(project.contributions.get(profile=self.owner).text, fields["contribution"])
        credit.refresh_from_db()
        self.assertEqual(credit.text, "Вёрстка карты")
        credit.delete()
        self.assertEqual(self.client.post(edit, fields).status_code, 404)
        self.assertFalse(project.contributions.filter(profile=self.peer).exists())

    def test_partial_storefront_and_closed_search_keep_filters(self):
        project = Project.objects.create(owner=self.owner, title="Атлас")
        url = reverse("projects:mine")
        page = self.client.get(url, {"q": "Атлас", "search": "0"}, HTTP_X_REQUESTED_WITH="ProjectStorefront")
        self.assertContains(page, 'class="sized-cards project-storefront"')
        self.assertNotContains(page, '<header class="mast">')
        self.assertFalse(page.context["search_open"])
        self.assertEqual(page.context["projects"], [project])
        self.assertContains(page, 'aria-label="Подборки проектов" hidden')
        self.assertNotContains(page, "<h1")
        self.assertNotContains(page, 'class="project-filter-toggle"')
        self.assertIn("X-Requested-With", page.headers["Vary"])
        self.assertRedirects(
            self.client.get(url, {"collection": "recruiting", "before": "old-cursor", "q": "Атлас"}),
            reverse("projects:mine", query={"q": "Атлас"}),
        )

    def test_project_visibility_matches_membership(self):
        project = Project.objects.create(owner=self.owner, title="Атлас", description="Карта", result_url="https://example.org")
        Contribution.objects.create(project=project, profile=self.peer, text="Вёрстка")
        self.peer.member.is_active = False
        self.peer.member.save()
        detail = reverse("projects:detail", args=[project.pk])
        self.assertNotContains(self.client.get(detail), self.peer.name)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(detail).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(detail).status_code, 302)
        self.peer.member.is_active = True
        self.peer.member.save()
        self.owner.member.is_active = False
        self.owner.member.save()
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertNotContains(self.client.get(reverse("projects:index")), project.title)
