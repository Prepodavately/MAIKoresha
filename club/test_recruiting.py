from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from projects.models import TeamOpening
from .models import Contribution, Membership, Profile, Project, Skill, SkillSuggestion, WorkExperience


class RecruitingTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("candidate")
        self.member = Membership.objects.create(user=self.owner, is_active=True)
        self.profile = Profile.objects.create(member=self.member, name="Алёна", study_group="8", seeks_internship=True)
        self.profile.skills.set(Skill.objects.filter(slug__in=["python", "sql"]))
        self.reader = get_user_model().objects.create_user("reader")
        other = Membership.objects.create(user=self.reader, is_active=True)
        Profile.objects.create(member=other, name="Борис", study_group="8")
        self.client.force_login(self.owner)
        self.job = {"organization": "Лаборатория", "role": "Аналитик", "start": "2024-01", "end": "2024-11", "description": "Собрала отчёт"}

    def test_search_combines_skills_unicode_text_and_overlapping_experience(self):
        for start in ["2024-01", "2024-05"]:
            self.assertRedirects(self.client.post(reverse("add_job"), {**self.job, "start": start}), reverse("person", args=[self.profile.pk]))
        self.client.force_login(self.reader)
        query = {"q": "аналитик ЛАБОРАТОРИЯ", "skill": ["python", "sql"], "experience": "junior", "opportunity": "internship"}
        result = self.client.get(reverse("find_people"), query)
        self.assertContains(result, self.profile.name)
        self.assertContains(result, "11 мес.")
        for changes in [{"experience": "middle"}, {"opportunity": "job"}, {"skill": ["python", "react"]}]:
            self.assertNotContains(self.client.get(reverse("find_people"), {**query, **changes}), self.profile.name)
        self.member.is_active = False
        self.member.save()
        self.assertNotContains(self.client.get(reverse("find_people"), query), self.profile.name)

    def test_map_results_and_directory_apply_the_same_filters(self):
        self.client.force_login(self.reader)
        query = {"skill": ["sql", "python"], "opportunity": "internship"}
        for route in ("home", "map_results", "directory"):
            for params, expected in [(query, [self.profile]), ({**query, "q": "Борис"}, [])]:
                with self.subTest(route=route, params=params):
                    page = self.client.get(reverse(route), params, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                    self.assertEqual([row["person"] for row in page.context["matches"]], expected)
        self.member.is_active = False
        self.member.save()
        self.assertNotContains(self.client.get(reverse("map_results"), query), self.profile.name)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("map_results")).status_code, 302)

    def test_map_and_directory_navigation_preserve_filters_and_panel_state(self):
        query = {"skill": ["python", "sql"], "q": "Алёна", "search": "0"}
        for route in ("directory", "home"):
            page = self.client.get(reverse(route), query)
            self.assertFalse(page.context["search_open"])
            result = self.client.get(reverse(route), query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual([row["person"] for row in result.context["matches"]], [self.profile])
            self.assertEqual(page.context["open_search_url"], reverse(route, query={**query, "search": "1"}))
            for other in ("home", "directory"):
                self.assertContains(page, f'href="{reverse(other, query=query).replace("&", "&amp;")}"')
            self.assertContains(page, 'aria-label="Аккаунт"')
            self.assertNotContains(page, "Фильтры на карте")
        partial = self.client.get(reverse("directory"), query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertContains(partial, 'class="map-catalog"')
        self.assertContains(partial, 'class="cards people-grid"')
        self.assertContains(partial, self.profile.name, count=1)
        self.assertNotContains(partial, '<summary>Каталог')
        self.assertNotContains(partial, 'id="club-search"')
        self.assertNotContains(partial, "Борис")
        self.assertIn("X-Requested-With", partial.headers["Vary"])
        self.assertTrue(self.client.get(reverse("find_people")).context["search_open"])

    def test_project_preview_rechecks_membership_visibility_and_team(self):
        project = Project.objects.create(owner=self.profile, title="Публичная работа")
        role = TeamOpening.objects.create(project=project, role="Дизайнер")
        Contribution.objects.create(profile=self.profile, project=project, text="Мой вклад")
        peer = self.reader.membership.profile
        legacy = Project.objects.create(owner=peer, title="Работа без авторского вклада")
        Contribution.objects.create(profile=self.profile, project=legacy, text="Проверка")
        request = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        fragment = self.client.get(reverse("directory"), {"previews": "defer"}, **request)
        url = reverse("person_projects", args=[self.profile.pk])
        self.assertContains(fragment, url)
        self.assertContains(fragment, "MAIProjects · 2")
        self.assertNotContains(fragment, role.role)
        self.assertContains(self.client.get(url), role.role)
        self.assertNotContains(self.client.get(url), reverse("projects:telegram_draft", args=[role.pk]))
        peer.member.is_active = False
        peer.member.save(update_fields=["is_active"])
        self.assertNotContains(self.client.get(url), legacy.title)
        self.assertContains(self.client.get(reverse("directory"), {"previews": "defer"}, **request), "MAIProjects · 1")
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_group_and_year_filters_combine_with_experience_and_legacy_course(self):
        self.profile.study_group = "М8О · 2 курс"
        self.profile.save()
        self.client.post(reverse("add_job"), self.job)
        query = {"group": "м8о · 2 курс", "year": "2", "experience": "junior", "skill": "sql"}
        for route in ("find_people", "home", "map_results", "directory"):
            for filters, expected in [(query, [self.profile]), ({**query, "group": "8"}, []), ({**query, "year": "1"}, [])]:
                result = self.client.get(reverse(route), filters, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                self.assertEqual([r["person"] for r in result.context["matches"]], expected)
        self.profile.study_year = 3
        self.profile.save()
        result = self.client.get(reverse("find_people"), {**query, "year": "3"})
        self.assertEqual([r["person"] for r in result.context["matches"]], [self.profile])

    def test_job_validation_edit_delete_and_ownership(self):
        self.client.post(reverse("add_job"), {**self.job, "end": "2023-01"})
        self.assertFalse(WorkExperience.objects.exists())
        self.client.post(reverse("add_job"), {**self.job, "end": ""})
        job = WorkExperience.objects.get()
        self.assertIsNone(job.end)
        url = reverse("edit_job", args=[job.pk])
        self.client.post(url, {**self.job, "role": "Разработчик"})
        self.assertContains(self.client.get(reverse("person", args=[self.profile.pk])), "Разработчик")
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(url, {"action": "delete"}).status_code, 404)
        self.client.force_login(self.owner)
        self.client.post(url, {"action": "delete"})
        self.assertFalse(WorkExperience.objects.exists())

    def test_add_from_settings_updates_only_workplaces_and_keeps_standalone_form(self):
        url = reverse("add_job", query={"section": "settings"})
        payload = {"organization": "Сбербанк", "role": "Аналитик", "work_flags": "1",
                   "is_current": "on", "is_visible": "on"}
        ajax = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        invalid = self.client.post(url, {**payload, "start": "2999-01"}, **ajax)
        self.assertEqual(invalid.status_code, 422)
        self.assertIn("Начало работы не может быть в будущем.", invalid.json()["html"])
        self.assertFalse(self.profile.jobs.exists())
        result = self.client.post(url, payload, **ajax)
        self.assertEqual(result.status_code, 200)
        markup = result.json()["html"]
        self.assertIn('id="experience"', markup)
        self.assertNotIn("<html", markup)
        self.assertIn("Аналитик", markup)
        self.assertEqual(self.profile.jobs.get().company_name, "Сбер")
        self.assertContains(self.client.get(url), 'id="editor-form"')
        self.assertRedirects(self.client.post(url, {**payload, "organization": "Лаборатория"}),
                             reverse("edit_profile", query={"section": "settings"}, fragment="experience"))

    def test_project_and_availability_filters_combine_with_skills_on_both_views(self):
        from projects.models import TeamOpening
        other = Profile.objects.get(member__user=self.reader)
        project = Project.objects.create(owner=self.profile, title="Команда")
        Contribution.objects.create(project=project, profile=self.profile)
        Contribution.objects.create(project=project, profile=other)
        opening = TeamOpening.objects.create(project=project, role="Фронтенд")
        other.seeks_project = True
        other.save()
        for query, expected in [
            ({"lens": "projects", "project": project.pk}, [self.profile, other]),
            ({"lens": "projects", "project": project.pk, "skill": ["python", "sql"]}, [self.profile]),
            ({"availability": "recruiting"}, [self.profile]),
            ({"availability": "seeking"}, [other]),
            ({"availability": "either"}, [self.profile, other]),
            ({"lens": "projects", "project": project.pk, "availability": "recruiting", "skill": "python"}, [self.profile]),
            ({"availability": "seeking", "skill": "python"}, []),
            ({"lens": "projects", "project": "invalid"}, []),
        ]:
            for route in ["home", "directory", "map_results"]:
                result = self.client.get(reverse(route), query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                self.assertEqual([row["person"] for row in result.context["matches"]], expected)
        opening.closed = True
        opening.save()
        self.assertEqual(self.client.get(reverse("directory"), {"availability": "recruiting"}).context["matches"], [])
        self.member.is_active = False
        self.member.save()
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse("directory"), {"lens": "projects", "project": project.pk}).context["matches"], [])

    def test_proposal_moderation_and_duplicate_handling(self):
        path = reverse("suggest_skill")
        form = {"name": "Радиосвязь", "category": "Инженерия и электроника", "reason": "Работа с антеннами"}
        self.client.post(path, form)
        self.client.post(path, {**form, "name": "РАДИОСВЯЗЬ"})
        self.assertEqual(SkillSuggestion.objects.count(), 1)
        self.assertFalse(Skill.objects.filter(name=form["name"]).exists())
        item = SkillSuggestion.objects.get()
        admin = get_user_model().objects.create_superuser("admin", password=None)
        self.client.force_login(admin)
        response = self.client.post(reverse("admin:club_skillsuggestion_changelist"), {"action": "approve", "_selected_action": [item.pk]})
        self.assertEqual(response.status_code, 302)
        skill = Skill.objects.get(name=form["name"])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("edit_profile")), skill.name)
        self.assertContains(self.client.get(reverse("find_people")), skill.name)
        self.assertContains(self.client.get(path), "Добавлен")
        self.assertContains(self.client.post(path, form), "уже есть")
        self.client.logout()
        for name in ["find_people", "add_job", "suggest_skill"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)

    def test_private_work_never_matches_keywords_experience_companies_or_help(self):
        private = self.profile.jobs.create(organization="Скрытое бюро", role="Уникальная должность",
            start="2020-01-01", is_visible=False, can_tell=True, can_refer=True)
        self.client.force_login(self.reader)
        fragment = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        for route in ["directory", "home", "map_results"]:
            for query in [{"q": "уникальная"}, {"company": private.organization}, {"role": "уникальная"},
                          {"experience": "senior"}, {"can_refer": "1"}, {"can_tell": "1"}]:
                with self.subTest(route=route, query=query):
                    self.assertFalse(self.client.get(reverse(route), query, **fragment).context["matches"])
        hints = reverse("company_suggestions")
        self.assertEqual(self.client.get(hints, {"q": "бюро"}).json()["companies"], [])
        self.assertNotContains(self.client.get(reverse("person", args=[self.profile.pk])), private.organization)
        star = self.client.get(reverse("star_card", args=[self.profile.pk])).json()
        self.assertNotIn(private.organization, star["career"])
        private.is_visible = True
        private.save(update_fields=["is_visible"])
        self.assertEqual(self.client.get(hints, {"q": "бюро"}).json()["companies"], [{"name": private.organization, "logo": ""}])
        self.member.is_active = False
        self.member.save()
        self.assertEqual(self.client.get(hints, {"q": "бюро"}).json()["companies"], [])
        self.assertEqual(self.client.get(reverse("star_card", args=[self.profile.pk])).status_code, 404)

    def test_additional_career_cards_use_the_same_number_of_queries(self):
        from projects.models import TeamOpening
        for i in range(8):
            user = get_user_model().objects.create_user(f"list-{i}")
            member = Membership.objects.create(user=user, is_active=True)
            person = Profile.objects.create(member=member, name=f"Кандидат {i}", seeks_job=True)
            person.jobs.create(organization="сбербанк", role="Аналитик", can_tell=True)
            project = Project.objects.create(owner=person, title=f"Проект {i}")
            TeamOpening.objects.create(project=project, role="Разработчик")
        query = {"company": "sber", "can_tell": "1", "seeking": "job", "recruiting": "1"}
        for route in ["home", "directory"]:
            counts = []
            for term, size in [("Кандидат 0", 1), ("Кандидат", 8)]:
                with CaptureQueriesContext(connection) as recorded:
                    response = self.client.get(reverse(route), {**query, "q": term}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                self.assertEqual(len(response.context["matches"]), size)
                self.assertContains(response, "companies/sber.svg")
                counts.append(len(recorded))
            self.assertEqual(*counts)
