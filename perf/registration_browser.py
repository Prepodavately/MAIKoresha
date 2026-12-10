"""Install Playwright's Chromium and WebKit, then run manage.py test perf.registration_browser."""
import os
import re
from unittest.mock import patch
from urllib.parse import urlencode

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.hashers import make_password
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core import mail
from django.http import HttpResponse
from django.test import override_settings
from django.urls import path, reverse
from django.utils.html import format_html
from playwright.sync_api import expect, sync_playwright

from club import providers
from club.models import GroupDirectoryEntry, Membership, Profile, RegistrationInvitation, VerifiedEmail
from config.urls import urlpatterns as production_urls


def authorize(request, provider):
    callback = request.GET["redirect_uri"]
    expected = f"http://localhost:{request.get_port()}" + reverse(provider + "_callback")
    if callback != expected:
        return HttpResponse(status=400)
    state = request.GET["state"]
    return HttpResponse(format_html(
        '<a href="{}">Подтвердить</a> <a href="{}">Отменить</a>',
        callback + "?" + urlencode({"code": "test-code", "state": state}),
        callback + "?" + urlencode({"error": "access_denied", "state": state}),
    ))


urlpatterns = [path("test-provider/<slug:provider>/", authorize), *production_urls]


@override_settings(ROOT_URLCONF=__name__, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   QUEUE_EMAIL=False, GITHUB_CLIENT_ID="test", GITHUB_CLIENT_SECRET="test",
                   TELEGRAM_CLIENT_ID="test", TELEGRAM_CLIENT_SECRET="test")
class RegistrationBrowserTests(StaticLiveServerTestCase):
    # Include the release's FK-linked application archive in PostgreSQL's test flush.
    available_apps = [config.name for config in apps.get_app_configs()]

    def submit_mail_code(self, page, address, action="Подтвердить почту"):
        expect(page.get_by_label("Код из письма")).to_have_attribute("inputmode", "numeric")
        self.assertEqual(mail.outbox[-1].to, [address.lower()])
        code = re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()
        page.get_by_label("Код из письма").fill(code)
        page.get_by_role("button", name=action).click()

    def fits(self, page):
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_administrator_copies_invitation_and_guest_joins(self):
        issuer = get_user_model().objects.create_user("issuer", is_staff=True, password="local browser fixture")
        issuer.user_permissions.add(Permission.objects.get(codename="manage_registration_invitation"))
        group = "М8О-103БВ-26"
        GroupDirectoryEntry.objects.get_or_create(code=group, defaults={"course": 1})
        address = "invited@example.org"
        url = self.live_server_url
        with sync_playwright() as pw:
            with pw.chromium.launch(channel=os.getenv("PERF_BROWSER_CHANNEL") or None) as browser, browser.new_context() as staff:
                staff.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
                page = staff.new_page()
                page.goto(url + reverse("admin:index"))
                page.locator("#id_username").fill("issuer")
                page.locator("#id_password").fill("local browser fixture")
                page.locator('input[type="submit"]').click()
                page.get_by_role("link", name="Приглашения", exact=True).first.click()
                page.get_by_role("button", name="Создать ссылку").click()
                page.get_by_role("button", name="Скопировать").click()
                expect(page.get_by_role("status")).to_have_text("Ссылка скопирована.")
                link = page.evaluate("navigator.clipboard.readText()")
                self.assertEqual(link, page.get_by_label("Ссылка-приглашение").input_value())
            with pw.webkit.launch() as browser, browser.new_context(**pw.devices["iPhone 13"]) as guest:
                page = guest.new_page()
                referrers = []
                page.on("request", lambda req: referrers.append(req.headers.get("referer", "")))
                page.goto(link)
                expect(page).to_have_url(url + reverse("invitation_accept"))
                expect(page.get_by_role("heading", name="Принять приглашение")).to_be_visible()
                page.get_by_label("Личная почта").fill(address)
                page.get_by_role("button", name="Получить код").click()
                self.submit_mail_code(page, address)
                expect(page).to_have_url(url + reverse("registration_profile"))
                page.get_by_label("Имя").fill("Анна")
                page.get_by_label("Фамилия").fill("Ли")
                page.locator("#id_course").select_option("1")
                page.get_by_label("Учебная группа").select_option(group)
                page.get_by_role("button", name="Перейти на карту").click()
                expect(page).to_have_url(url + "/")
                expect(page.locator(".map-star.self")).to_be_visible()
                guest.clear_cookies()
                page.goto(url + reverse("login"))
                page.get_by_label("Почта").fill(address)
                page.get_by_role("button", name="Войти по коду").click()
                self.submit_mail_code(page, address)
                expect(page).to_have_url(url + "/")
                expect(page.locator(".map-star.self")).to_be_visible()
                self.assertFalse(any(link.split("#")[1] in header for header in referrers))
        self.assertEqual(RegistrationInvitation.objects.get().used_by.profile.name, "Анна Ли")

    def test_mobile_login_and_registration_layout(self):
        with sync_playwright() as pw:
            with pw.webkit.launch() as browser:
                for width in (320, 375, 393):
                    device = {**pw.devices["iPhone 13"], "viewport": {"width": width, "height": 812}}
                    with self.subTest(width=width), browser.new_context(**device) as context:
                        page = context.new_page()
                        page.goto(self.live_server_url + reverse("login"))
                        logo = page.get_by_role("img", name="MAIKoresha")
                        expect(logo).to_be_visible()
                        self.assertGreater(logo.bounding_box()["width"], 0)
                        for screen in ("login", "register"):
                            if screen == "register":
                                page.get_by_role("link", name="Зарегистрироваться").click()
                            email = page.locator('input[type="email"]')
                            email.focus()
                            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                            self.assertGreaterEqual(email.evaluate("el => parseFloat(getComputedStyle(el).fontSize)"), 16)
                            for item in page.locator(".auth-page input:visible, .auth-page button:visible").all():
                                rect = item.bounding_box()
                                self.assertGreaterEqual(rect["x"], 0)
                                self.assertLessEqual(rect["x"] + rect["width"], width + 1)

    def password_lifecycle(self, page, personal, initial):
        url = self.live_server_url
        page.goto(url + reverse("account_settings"))
        page.get_by_role("link", name="Сменить пароль").click()
        self.fits(page)
        changed = "Листва вдоль дальней дороги 85"
        recovered = "  Фонарь у старого маяка 75 🌙  "
        page.locator("[name=old_password]").fill(initial)
        page.locator("[name=new_password1]").fill(changed)
        page.locator("[name=new_password2]").fill(changed)
        page.get_by_role("button", name="Сохранить пароль").click()
        expect(page).to_have_url(url + reverse("account_settings"))
        page.context.clear_cookies()
        page.goto(url)
        page.get_by_label("Почта").fill(personal)
        page.get_by_label("Пароль").fill(initial)
        page.get_by_role("button", name="Войти с паролем", exact=True).click()
        expect(page.get_by_text("Неверная почта или пароль.")).to_be_visible()
        expect(page.get_by_label("Почта")).to_have_value(personal)
        expect(page.get_by_label("Пароль")).to_have_value("")
        page.get_by_label("Пароль").fill(changed)
        page.get_by_role("button", name="Войти с паролем", exact=True).click()
        expect(page).to_have_url(url + "/")
        previous_session = page.context.storage_state()
        page.context.clear_cookies()
        page.goto(url)
        page.get_by_label("Почта").fill(personal)
        page.get_by_role("link", name="Забыли пароль?").click()
        page.get_by_label("Подтверждённая личная почта").fill(personal)
        page.get_by_role("button", name="Получить код").click()
        self.fits(page)
        self.submit_mail_code(page, personal, "Подтвердить код")
        self.fits(page)
        page.locator("[name=new_password1]").fill(recovered)
        page.locator("[name=new_password2]").fill(recovered)
        page.get_by_role("button", name="Сохранить пароль").click()
        expect(page).to_have_url(url + reverse("login"))
        with page.context.browser.new_context(storage_state=previous_session) as old:
            stale = old.new_page()
            stale.goto(url)
            expect(stale.get_by_role("heading", name="Вход", exact=True)).to_be_visible()
        page.get_by_label("Почта").fill(personal)
        page.get_by_label("Пароль").fill(recovered)
        page.get_by_role("button", name="Войти с паролем", exact=True).click()
        expect(page).to_have_url(url + "/")
        for secret in (initial, changed, recovered):
            self.assertNotIn(secret, page.url)
            self.assertFalse(page.evaluate("(s) => [localStorage,sessionStorage].some(v => JSON.stringify(v).includes(s))", secret))

    def legacy_logins(self, context, width):
        page = context.new_page()
        mai = f"alumni-{width}@mai.education"
        for address in (mai, f"alumni-{width}@example.org"):
            context.clear_cookies()
            page.goto(self.live_server_url)
            page.get_by_label("Почта").fill(address)
            if address == mai:
                page.get_by_role("button", name="Войти по коду", exact=True).click()
                self.submit_mail_code(page, mai)
            else:
                page.get_by_label("Пароль").fill("old-pass")
                page.get_by_role("button", name="Войти с паролем", exact=True).click()
            expect(page).to_have_url(self.live_server_url + "/")
            page.goto(self.live_server_url + "/me/")
            expect(page.locator('[name="name"]')).to_have_value(f"Выпускник {width}")

    def passwordless_login(self, page, mai, personal):
        url = self.live_server_url
        page.goto(url + reverse("account_settings"))
        page.get_by_label("Личная почта", exact=True).fill(personal)
        page.get_by_role("button", name="Отправить код подтверждения").click()
        self.submit_mail_code(page, mai)
        self.submit_mail_code(page, personal)
        page.context.clear_cookies()
        page.goto(url)
        page.get_by_label("Почта").fill(personal)
        page.get_by_role("button", name="Войти по коду", exact=True).click()
        self.submit_mail_code(page, personal)
        expect(page).to_have_url(url + "/")
        page.goto(url + reverse("change_password"))
        page.get_by_role("button", name="Получить код").click()
        self.submit_mail_code(page, personal, "Подтвердить код")
        value = "Первый пароль для личной почты 12"
        page.locator("[name=new_password1]").fill(value)
        page.locator("[name=new_password2]").fill(value)
        page.get_by_role("button", name="Сохранить пароль").click()
        page.get_by_label("Почта").fill(personal)
        page.get_by_label("Пароль").fill(value)
        page.get_by_role("button", name="Войти с паролем", exact=True).click()
        expect(page).to_have_url(url + "/")

    def run_path(self, ctx, method, width):
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(7000)
        name = f"{method}-{width}"
        address = name + "@mai.education"
        personal = name + "@example.org"
        password = "Local-fixture-Password-27"
        url = self.live_server_url
        page.goto(url)
        logo = page.get_by_role("img", name="MAIKoresha")
        expect(logo).to_be_visible()
        expect(logo).to_have_count(1)
        self.assertTrue(logo.evaluate("el => el.getBBox().width > 0 && el.getBoundingClientRect().right <= innerWidth"))
        expect(page.get_by_role("heading", name="Вход", exact=True)).to_be_visible()
        self.fits(page)
        expect(page.get_by_label("Пароль")).to_be_visible()
        field = page.get_by_label("Почта")
        field.focus()
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
        page.evaluate("navigator.clipboard.writeText('student@gmail.com')")
        page.keyboard.press("Control+v")
        expect(page.get_by_label("Пароль")).to_be_visible()
        page.get_by_label("Пароль").fill("previously entered")
        # A browser restoring a form may set the value without an input event.
        field.evaluate("(el, val) => { el.value = val; window.dispatchEvent(new Event('pageshow')); }", f"code-{name}@MAI.EDUCATION")
        expect(page.get_by_label("Пароль")).to_be_visible()
        expect(page.get_by_label("Пароль")).to_have_value("previously entered")
        if method == "password":
            page.get_by_role("button", name="Войти по коду", exact=True).click()
            expect(page.get_by_role("heading", name="Введите код из письма")).to_be_visible()
            page.get_by_role("link", name="Изменить адрес").click()
        page.get_by_role("link", name="Зарегистрироваться", exact=True).click()
        expect(page.get_by_role("heading", name="Введите почту МАИ")).to_be_visible()
        expect(page.get_by_text("Открыть почту МАИ")).to_have_attribute("target", "_blank")
        self.fits(page)
        page.get_by_label("Почта").fill(address)
        page.get_by_role("button", name="Получить код").click()
        expect(page.get_by_role("heading", name="Введите код из письма")).to_be_visible()
        self.fits(page)
        self.submit_mail_code(page, address)
        page.goto(url + "/register/")
        expect(page.get_by_text("Обычная регистрация")).to_be_visible()
        self.fits(page)
        if method == "password":
            page.get_by_label("Личная почта").fill(personal)
            page.get_by_label("Пароль").fill(password)
            page.get_by_role("button", name="Зарегистрироваться", exact=True).click()
            page.goto(url + "/register/")
            self.submit_mail_code(page, personal)
        else:
            button = page.get_by_role("button", name="Зарегистрироваться через " + method, exact=True)
            button.click()
            page.get_by_text("Отменить").click()
            expect(button).to_be_visible()
            button.click()
            page.get_by_text("Подтвердить", exact=True).click()
        page.goto(url)
        expect(page.get_by_role("heading", name="Имя и учебная группа")).to_be_visible()
        self.fits(page)
        if method == "password":
            page.get_by_text("Моей группы нет в списке").click()
            page.get_by_label("Полный код вашей группы").fill("М8О-199БВ-26")
            page.get_by_role("button", name="Сообщить о группе").click()
            expect(page.get_by_text("Запрос на проверке", exact=False)).to_be_visible()
        page.get_by_label("Имя").fill("Анна")
        page.get_by_label("Фамилия").fill(name)
        course = page.locator("#id_course")
        group = page.get_by_label("Учебная группа")
        course.select_option("2")
        group.select_option("М8О-201БВ-25")
        course.select_option("1")
        expect(group).to_have_value("")
        expect(group.locator('option[value="М8О-201БВ-25"]')).to_have_count(0)
        if method == "password":
            group.evaluate("(el) => el.add(new Option('М8О-201БВ-25', 'М8О-201БВ-25'))")
            group.select_option("М8О-201БВ-25")
            page.get_by_role("button", name="Перейти на карту").click()
            expect(page.get_by_text("Выберите группу своего курса.")).to_be_visible()
        group.select_option("М8О-103БВ-26")
        page.get_by_role("button", name="Перейти на карту").click()
        expect(page).to_have_url(url + "/")
        welcome = page.locator(".welcome-note")
        expect(welcome.get_by_role("link", name="Заполнить профиль")).to_be_visible()
        welcome.get_by_role("link", name="Заполнить профиль").click(trial=True)
        self.assertNotIn("hh.ru", welcome.inner_text())
        for label in ("GitHub", "Telegram"):
            self.assertEqual(label in welcome.inner_text(), method != label)
        page.reload()
        expect(welcome).to_have_count(0)
        if method == "Telegram":
            page.goto(url + reverse("edit_profile") + "?section=settings#service-telegram")
            service = page.locator("#service-telegram")
            service.get_by_role("button", name="Отвязать Telegram").click()
            attach = service.get_by_role("button", name="Привязать Telegram")
            attach.click()
            page.get_by_text("Отменить", exact=True).click()
            expect(service.get_by_role("status")).to_contain_text("Авторизация через Telegram отменена")
            attach.click()
            page.get_by_text("Подтвердить", exact=True).click()
            expect(service.get_by_role("status")).to_contain_text("Аккаунт Telegram подключён")
            expect(attach).to_have_count(0)
            expect(service.get_by_role("button", name="Отвязать Telegram")).to_be_visible()
        ctx.clear_cookies()
        page.goto(url)
        if method == "password":
            page.get_by_label("Почта").fill(personal)
            page.get_by_label("Пароль").fill(password)
            page.get_by_role("button", name="Войти с паролем", exact=True).click()
        else:
            page.get_by_role("button", name="Войти через " + method).click()
            page.get_by_text("Подтвердить", exact=True).click()
        expect(page).to_have_url(url + "/")
        page.goto(url + reverse("account"))
        expect(page.get_by_role("heading", name="Общие настройки", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="Как видят одногруппники")).to_have_count(0)
        expect(page.locator("footer")).to_have_count(0)
        page.get_by_role("link", name="Настройки профиля", exact=True).click()
        preview = page.locator(".editor header").get_by_role("link", name="Как видят одногруппники")
        expect(preview).to_be_visible()
        expect(page.locator("#connections .provider-row")).to_have_count(2)
        self.fits(page)
        expect(page.locator('[name="name"]')).to_have_value("Анна " + name)
        if method == "password":
            self.password_lifecycle(page, personal, password)
        elif method == "GitHub":
            self.passwordless_login(page, address, personal)
        self.assertEqual(errors, [])

    def test_registration_and_returning_login(self):
        for course, code in ((1, "М8О-103БВ-26"), (2, "М8О-201БВ-25")):
            GroupDirectoryEntry.objects.get_or_create(code=code, defaults={"course": course, "source": "https://mai.ru/"})
        # A distinct origin exercises the actual browser redirect and session-cookie boundary.
        provider_origin = self.live_server_url.replace("://localhost:", "://127.0.0.1:")
        urls = {key: provider_origin + "/test-provider/" + key + "/" for key in ("github", "telegram")}
        sizes = ((390, 844), (1440, 900))
        for width, _ in sizes:
            user = get_user_model().objects.create(username=f"alumni-{width}", password=make_password("old-pass", hasher="pbkdf2_sha256"))
            member = Membership.objects.create(user=user, is_active=True)
            Profile.objects.create(member=member, name=f"Выпускник {width}", study_group="М8О-103БВ-26")
            for kind, domain in (("mai", "mai.education"), ("personal", "example.org")):
                VerifiedEmail.objects.create(member=member, kind=kind, address=f"alumni-{width}@{domain}")
        with patch.dict(providers.AUTHORIZE_URLS, urls), sync_playwright() as pw:
            browser = pw.chromium.launch(channel=os.getenv("PERF_BROWSER_CHANNEL") or None, headless=True)
            for width, height in sizes:
                for method in ("password", "GitHub", "Telegram"):
                    identity = {"external_id": str(width), "username": "student", "details": {}, "url": ""}
                    with (
                        self.subTest(width=width, method=method),
                        patch.object(providers, "github_identity", return_value=identity),
                        patch.object(providers, "telegram_identity", return_value=identity),
                        browser.new_context(viewport={"width": width, "height": height},
                                            is_mobile=width < 500, has_touch=width < 500) as ctx,
                    ):
                        self.run_path(ctx, method, width)
                with self.subTest(width=width, method="legacy"), browser.new_context(
                    viewport={"width": width, "height": height}, is_mobile=width < 500, has_touch=width < 500,
                ) as ctx:
                    self.legacy_logins(ctx, width)
            browser.close()
        self.assertEqual(get_user_model().objects.filter(username__startswith="alumni-", password__startswith="argon2$argon2id$").count(), 2)
