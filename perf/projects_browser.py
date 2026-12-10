"""Run with Playwright's WebKit and Chromium: manage.py test perf.projects_browser."""
import os

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from club.models import Contribution, Membership, Profile, Project
from projects.models import TeamOpening


class StorefrontBrowserTests(StaticLiveServerTestCase):
    available_apps = [app.name for app in apps.get_app_configs()]

    def test_project_controls_and_direct_urls_for_each_role(self):
        people = {}
        cookies = {}
        for role in ("owner", "teammate", "reader", "suspended", "candidate"):
            user = get_user_model().objects.create_user(role)
            member = Membership.objects.create(user=user, is_active=role != "suspended")
            people[role] = Profile.objects.create(member=member, name=role, study_group="М8О-103БВ-26")
            client = Client()
            client.force_login(user)
            cookie = client.cookies[settings.SESSION_COOKIE_NAME]
            cookies[role] = {"name": cookie.key, "value": cookie.value, "url": self.live_server_url}
        project = Project.objects.create(owner=people["owner"], title="Доступ к проекту")
        Contribution.objects.create(profile=people["teammate"], project=project, text="Сборка")
        detail = self.live_server_url + reverse("projects:detail", args=[project.pk])
        editor = self.live_server_url + reverse("projects:edit", args=[project.pk])
        with sync_playwright() as pw, pw.chromium.launch(channel=os.getenv("PERF_BROWSER_CHANNEL") or None) as browser:
            for role in ("teammate", "reader", "suspended", "owner"):
                with self.subTest(role=role), browser.new_context(viewport={"width": 390, "height": 844}) as ctx:
                    ctx.add_cookies([cookies[role]])
                    page = ctx.new_page()
                    self.assertEqual(page.goto(detail).status, 403 if role == "suspended" else 200)
                    edit_link = page.get_by_role("link", name="Редактировать", exact=True)
                    expect(edit_link).to_have_count(int(role in ("owner", "teammate")))
                    expect(page.locator("#project-team")).to_have_count(int(role == "owner"))
                    self.assertEqual(page.goto(editor).status, {"suspended": 403, "reader": 404}.get(role, 200))
                    expect(page.locator("#opening-rows")).to_have_count(int(role == "owner"))
                    if role == "owner":
                        page.goto(detail)
                        page.locator("#project-team summary").click()
                        page.locator("#project-team select").select_option(str(people["candidate"].pk))
                        page.get_by_role("button", name="Добавить в команду").click()
                        expect(page.locator(".project-credit").filter(has_text="candidate")).to_be_visible()

    def test_mobile_and_desktop_navigation(self):
        user = get_user_model().objects.create_user("editor")
        author = get_user_model().objects.create_user("author")
        me, owner = [Profile.objects.create(member=Membership.objects.create(user=u, is_active=True),
                                             name=u.username, study_group="М8О-103БВ-26") for u in (user, author)]
        joined = Project.objects.create(owner=owner, title="Атлас", description="Карта")
        Contribution.objects.create(profile=me, project=joined, text="Интерфейс")
        TeamOpening.objects.create(project=joined, role="Дизайнер")
        Project.objects.create(owner=me, title="Семинар")
        Project.objects.create(owner=owner, title="Архив")
        self.client.force_login(user)
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME]
        with sync_playwright() as pw:
            for mobile in (True, False):
                engine = pw.webkit if mobile else pw.chromium
                launch = {} if mobile else {"channel": os.getenv("PERF_BROWSER_CHANNEL") or None}
                device = pw.devices["iPhone 13"] if mobile else {"viewport": {"width": 1366, "height": 900}}
                with self.subTest(mobile=mobile), engine.launch(**launch) as browser, browser.new_context(**device) as ctx:
                    ctx.add_cookies([{"name": cookie.key, "value": cookie.value, "url": self.live_server_url}])
                    page = ctx.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(self.live_server_url)
                    if mobile:
                        page.locator(".app-picker summary img").tap()
                        page.get_by_role("link", name="MAIProjects", exact=True).tap()
                    else:
                        page.locator(".app-picker").hover()
                        page.get_by_role("link", name="MAIProjects", exact=True).click()
                    expect(page).to_have_url(self.live_server_url + reverse("projects:index"))
                    page.evaluate("window.originalDocument = document")
                    cards = page.locator(".project-grid article")
                    collections = page.get_by_role("navigation", name="Подборки проектов")
                    all_projects = page.get_by_role("link", name="Все проекты", exact=True)
                    my_projects = page.get_by_role("link", name="С моим участием", exact=True)
                    expect(cards).to_have_count(3)
                    expect(collections).to_be_visible()
                    tabs = [link.bounding_box() for link in collections.get_by_role("link").all()]
                    add = page.get_by_role("link", name="Добавить проект").bounding_box()
                    for tab in tabs:
                        self.assertAlmostEqual(tab["y"], tabs[0]["y"], delta=1)
                        self.assertAlmostEqual(tab["height"], tabs[0]["height"], delta=1)
                    if mobile:
                        self.assertGreaterEqual(add["y"], tabs[0]["y"] + tabs[0]["height"])
                        self.assertAlmostEqual(add["x"], tabs[0]["x"], delta=1)
                        self.assertAlmostEqual(add["x"] + add["width"], tabs[-1]["x"] + tabs[-1]["width"], delta=1)
                    else:
                        self.assertAlmostEqual(add["y"], tabs[0]["y"], delta=1)
                        self.assertAlmostEqual(add["height"], tabs[0]["height"], delta=1)
                        self.assertGreater(add["x"], tabs[-1]["x"] + tabs[-1]["width"])
                    expect(page.locator(".project-storefront h1")).to_have_count(0)
                    my_projects.click()
                    expect(cards).to_have_count(2)
                    expect(collections).to_be_hidden()
                    expect(page.locator(".project-storefront h1")).to_have_count(0)
                    expect(page.get_by_role("link", name="Добавить проект")).to_be_visible()
                    expect(page.get_by_role("link", name="Редактировать Атлас")).to_have_attribute(
                        "href", reverse("projects:edit", args=[joined.pk]))
                    all_projects.click()
                    expect(cards).to_have_count(3)
                    expect(collections).to_be_visible()
                    page.get_by_role("link", name="Ищут в команду", exact=True).click()
                    expect(cards).to_have_count(1)
                    page.get_by_role("link", name="Новое за 7 дней").click()
                    expect(page.get_by_role("link", name="Новое за 7 дней")).to_have_attribute("aria-current", "page")
                    expect(cards).to_have_count(3)
                    page.go_back()
                    expect(cards).to_have_count(1)
                    page.get_by_role("link", name="Поиск проектов").click()
                    page.get_by_role("searchbox").fill("Семинар")
                    expect(cards).to_have_count(0)
                    page.get_by_role("link", name="Закрыть поиск").click()
                    expect(page.locator("#project-search")).to_be_hidden()
                    my_projects.click()
                    expect(my_projects).to_have_attribute("aria-current", "page")
                    expect(collections).to_be_hidden()
                    expect(cards).to_have_count(1)
                    expect(cards.first).to_contain_text("Семинар")
                    self.assertNotIn("collection=", page.url)
                    all_projects.click()
                    expect(collections).to_be_visible()
                    page.get_by_role("link", name="Поиск проектов").click()
                    page.get_by_role("link", name="Сбросить фильтры").click()
                    expect(cards).to_have_count(3)
                    self.assertTrue(page.evaluate("window.originalDocument === document"))
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), page.viewport_size["width"])
                    page.get_by_role("link", name="Закрыть поиск").click()
                    page.get_by_role("link", name="С моим участием", exact=True).click()
                    page.get_by_role("link", name="Редактировать Атлас").click()
                    page.locator("#id_contribution").fill("Дизайн интерфейса")
                    page.get_by_role("button", name="Сохранить", exact=True).click()
                    expect(page).to_have_url(self.live_server_url + reverse("projects:detail", args=[joined.pk]))
                    expect(page.locator(".project-credit")).to_contain_text("Дизайн интерфейса")
                    self.assertEqual(errors, [])
