import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from projects.models import TeamOpening
from .galaxies import BATCH
from .models import Contribution, Membership, Profile, Project, Skill


class GalaxyMapTests(TestCase):
    def person(self, name, group="", **fields):
        user = get_user_model().objects.create_user(name)
        member = Membership.objects.create(user=user, is_active=True)
        return Profile.objects.create(member=member, name=name, study_group=group, **fields)

    def test_map_json_round_trips_unicode_and_html_delimiters(self):
        name = "Юля </script> & <звезда>"
        viewer = self.person(name, "М8О-101БВ-26")
        self.client.force_login(viewer.member.user)
        document = self.client.get(reverse("home")).content.decode()
        payload = document.split('<script id="galaxy-map" type="application/json">', 1)[1].split("</script>", 1)[0]
        self.assertIn("Юля", payload)
        person = json.loads(payload)["people"][0]
        self.assertEqual(self.client.get(reverse("initial_sky")).json(), json.loads(payload))
        self.assertEqual(person["name"], name)
        page = self.client.get(reverse("star_page"), {"region": person["region"]})
        self.assertEqual(page.json()["people"], [person])

    def test_admin_badge_is_shown_on_member_profile_and_map_preview(self):
        viewer = self.person("Участник")
        admin = self.person("Администратор")
        admin.member.user.is_staff = True
        admin.member.user.save(update_fields=["is_staff"])
        project = Project.objects.create(owner=admin, title="Портал")
        self.client.force_login(viewer.member.user)

        badge = '<span class="admin-badge">Админ</span>'
        self.assertContains(self.client.get(reverse("person", args=[admin.pk])), badge)
        self.assertNotContains(self.client.get(reverse("person", args=[viewer.pk])), badge)
        self.assertNotContains(self.client.get(reverse("projects:detail", args=[project.pk])), badge)
        self.assertTrue(self.client.get(reverse("star_card", args=[admin.pk])).json()["is_staff"])
        self.assertFalse(self.client.get(reverse("star_card", args=[viewer.pk])).json()["is_staff"])

    def test_connections_without_shared_project_and_empty_states(self):
        viewer = self.person("Viewer", "М8О-101Б-26")
        selected = self.person("Coauthor", "М8О-202Б-25")
        bridge = self.person("Shared colleague")
        unrelated = self.person("Unrelated")
        first = Project.objects.create(owner=viewer, title="First")
        second = Project.objects.create(owner=selected, title="Second")
        for project in (first, second):
            Contribution.objects.create(profile=bridge, project=project, text="Coauthor")
        self.client.force_login(viewer.member.user)
        details = self.client.get(reverse("star_card", args=[selected.pk])).json()
        self.assertEqual(details["shared"], [])
        self.assertEqual(details["coauthors"], [{"id": bridge.pk, "name": bridge.name}])
        empty = self.client.get(reverse("star_card", args=[unrelated.pk])).json()
        self.assertEqual((empty["shared"], empty["coauthors"]), ([], []))
        bridge.member.is_active = False
        bridge.member.save()
        self.assertEqual(self.client.get(reverse("star_card", args=[selected.pk])).json()["coauthors"], [])
        user = get_user_model().objects.create_user("Reader without profile")
        Membership.objects.create(user=user, is_active=True)
        self.client.force_login(user)
        details = self.client.get(reverse("star_card", args=[selected.pk])).json()
        self.assertTrue(details["needs_profile"])
        self.assertIn("Заполните свой профиль", details["message"])

    def test_nearest_then_cursor_and_missing_cohorts(self):
        for i in range(BATCH + 5):
            self.person(f"alum-{i}", is_graduate=True, graduation_year=2025)
        viewer = self.person("Graduate viewer", "М8О-403БВ-22", is_graduate=True, graduation_year=2025)
        unknown = self.person("Unknown course")
        undated = self.person("Unknown year", is_graduate=True)
        self.client.force_login(viewer.member.user)
        sky = self.client.get(reverse("home")).context["sky"]
        self.assertIn(viewer.pk, [p["id"] for p in sky["people"]])
        self.assertEqual(len(sky["people"]), BATCH + 1)
        self.assertEqual({p["region"] for p in sky["people"]}, {"alumni:2025"})
        groups = {c["id"]: c for g in sky["galaxies"] for c in g["clusters"]}
        self.assertEqual(groups["alumni:"]["label"], "Год выпуска не указан")
        self.assertIn("unknown:", groups)
        next_page = self.client.get(reverse("star_page"), {"region": sky["nearest"], "after": sky["after"]}).json()
        self.assertIsNone(next_page["after"])
        self.assertEqual(len({p["id"] for p in sky["people"] + next_page["people"]}), BATCH + 6)
        for profile in (unknown, undated):
            self.client.force_login(profile.member.user)
            self.assertRedirects(self.client.get(reverse("home")), reverse("complete_profile"))
            from .galaxies import first_sky
            first = first_sky(profile.member)
            self.assertIsNone(first["nearest"])
            self.assertEqual([p["id"] for p in first["people"]], [profile.pk])

    def test_graduation_moves_existing_star_and_keeps_cross_course_team(self):
        owner = self.person("Lead", "М8О-401Б-22")
        web = self.person("Web", "М8О-101Б-26")
        data = self.person("Data", "М8О-202Б-25", seeks_project=True)
        project = Project.objects.create(owner=owner, title="Атлас")
        for p in (web, data):
            Contribution.objects.create(profile=p, project=project, text="Участник")
        TeamOpening.objects.create(project=project, role="Designer")
        owner.is_graduate = True
        owner.save(update_fields=["is_graduate"])
        self.client.force_login(owner.member.user)
        self.client.post(reverse("edit_profile"), {"name": owner.name, "study_group": owner.study_group,
            "graduation_year": "2026", "skills": [Skill.objects.first().pk]})
        owner.refresh_from_db()
        self.assertTrue(owner.is_graduate)
        sky = self.client.get(reverse("home")).context["sky"]
        self.assertEqual(sky["nearest"], "alumni:2026")
        self.assertEqual([p["id"] for p in sky["people"]], [owner.pk])
        roles = self.client.get(reverse("star_page"), {"project": project.pk}).json()["people"]
        self.assertEqual({p["region"].split(":")[0] for p in roles}, {"alumni", "1", "2"})
        self.assertEqual([p["id"] for p in roles if p["available"]], [data.pk])
        self.assertTrue(self.client.get(reverse("map_projects")).json()["projects"][0]["recruiting"])
        card = self.client.get(reverse("star_card", args=[web.pk])).json()
        self.assertEqual(card["shared"], [{"id": project.pk, "title": project.title}])
        self.assertEqual(card["coauthors"], [{"id": data.pk, "name": data.name}])
        web.member.is_active = False
        web.member.save()
        self.assertEqual(self.client.get(reverse("star_card", args=[web.pk])).status_code, 404)
        visible = self.client.get(reverse("star_page"), {"project": project.pk}).json()["people"]
        self.assertNotIn(web.pk, [p["id"] for p in visible])
        self.client.logout()
        for route, args in [("map_projects", []), ("star_page", []), ("star_card", [owner.pk])]:
            self.assertEqual(self.client.get(reverse(route, args=args)).status_code, 302)
