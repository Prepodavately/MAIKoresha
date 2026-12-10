"""Exercise member login, profile, avatar and project forms in mobile Chromium on loopback."""
import argparse
import json
import os
import re
import statistics
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd()))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core import mail
from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler
from django.core.wsgi import get_wsgi_application
from django.db import connections
from django.test import override_settings
from playwright.sync_api import sync_playwright

from club.models import CachedThumbnail, EmailCode, Membership, Profile, VerifiedEmail
from fixture import image_bytes
from projects.covers import cover_version


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def visit(browser, base, data, cpu):
    token = uuid.uuid4().hex
    address = f"perf-ui-{token}@{settings.MAI_EMAIL_DOMAIN}"
    repository = f"https://github.com/example/perf-{token}"
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True,
                                  has_touch=True, device_scale_factor=2, reduced_motion="reduce")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    cdp = context.new_cdp_session(page)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": cpu})
    page.add_init_script("""
      window.formLongTasks = [];
      new PerformanceObserver(list => window.formLongTasks.push(...list.getEntries()))
        .observe({type:'longtask', buffered:true});
      document.addEventListener('submit', () => {
        sessionStorage.setItem('save-submit', performance.timeOrigin + performance.now());
      }, true);
    """)
    result = {}

    def submit(name, button, visible):
        with page.expect_navigation(wait_until="commit"):
            page.locator(button).click(no_wait_after=True)
        page.locator(visible).first.wait_for()
        total, client_ms, busy = page.evaluate("""() => new Promise(resolve => requestAnimationFrame(() => {
          const visible = performance.now(), nav = performance.getEntriesByType('navigation')[0];
          resolve([performance.timeOrigin + visible - Number(sessionStorage.getItem('save-submit')),
            visible - nav.responseEnd, window.formLongTasks.reduce((sum, task) => sum + task.duration, 0)]);
        }))""")
        result[name] = round(total)
        result[name + "/after-html-ms"] = round(client_ms)
        result[name + "/long-tasks-ms"] = round(busy)

    def photo(name):
        image = page.locator(".project-sheet > .project-cover img")
        image.scroll_into_view_if_needed()
        result[name] = round(image.evaluate("""async el => {
          await el.decode();
          if (!el.naturalWidth) throw Error('missing cover');
          return performance.timeOrigin + performance.now() - Number(sessionStorage.getItem('save-submit'));
        }"""))

    def create_member():
        try:
            user = get_user_model().objects.create_user(username=token, email=address)
            member = Membership.objects.create(user=user, is_active=True)
            VerifiedEmail.objects.create(member=member, kind="mai", address=address)
            Profile.objects.create(member=member, name="Участник стенда", study_group="М8О-103БВ-26")
        finally:
            connections.close_all()

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(create_member).result()
        page.goto(base + "/login/")
        page.locator("[name=email]").fill(address)
        submit("request-to-code-form", "[name=use_code]", "[name=code]")
        letter = next(msg for msg in reversed(mail.outbox) if msg.to == [address])
        code = re.search(r"\b\d{6}\b", letter.body)[0]
        page.locator("[name=code]").fill(code)
        submit("new-login-to-map", "form:has([name=code]) button[type=submit]", "#star-stage")
        hit_time = page.wait_for_function("""() => {
          for (const star of document.querySelectorAll('.map-star:not([hidden])')) {
            const r = star.getBoundingClientRect();
            if (document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('.map-star') !== star) continue;
            star.click();
            if (!document.querySelector('#star-card:not([hidden]) h2')?.textContent) continue;
            return performance.timeOrigin + performance.now() - Number(sessionStorage.getItem('save-submit'));
          }
        }""")
        result["new-login-to-first-card"] = round(hit_time.json_value())
        page.goto(base + "/me/?section=projects")
        page.locator("[name=name]").fill("Проверка форм")
        page.locator("[name=study_group]").fill("М8О-103БВ-26")
        skill_group = page.locator("#profile-skills details").first
        skill_group.locator("summary").click()
        skill_group.locator("label").first.click()
        submit("profile-to-project-editor", "button[form=editor-form]", "[name=title]")
        page.goto(base + "/me/")
        upload = {"name": "photo.jpg", "mimeType": "image/jpeg", "buffer": data}
        page.locator("[name=photo]").set_input_files(upload)
        submit("avatar-to-settings", "#avatar button", "#avatar [value=upload]:checked")
        assert page.locator(".account-photo").evaluate("async img => {await img.decode(); return img.naturalWidth}") == 64
        page.goto(base + "/projects/new/")
        page.locator("[name=title]").fill("Проект на стенде")
        page.locator("[name=description]").fill("Проверка загрузки проекта")
        next_step = page.locator("#project-wizard [data-next]")
        next_step.click()  # stack
        next_step.click()  # team
        page.locator("[name=contribution]").fill("Разработка")
        next_step.click()  # links
        page.locator("[name=repository_url]").fill(repository)
        next_step.click()  # photos
        next_step.click()  # recruitment
        next_step.click()  # review
        submit("repository-save-to-project", "#project-wizard [type=submit]", ".project-sheet h1")
        photo("repository-save-to-cover")
        submit("refresh-to-project", "form[action$='/cover/refresh/'] button", ".project-sheet h1")
        photo("refresh-to-cover")
        page.locator("a[href$='/edit/']").first.click()
        page.locator("[name=cover_file]").set_input_files(upload)
        submit("cover-upload-to-project", "button[form=editor-form]", ".project-sheet h1")
        photo("cover-upload-to-image")
        saved = page.locator(".project-sheet > .project-cover img").get_attribute("src")
        page.reload()
        image = page.locator(".project-sheet > .project-cover img")
        assert image.get_attribute("src") == saved
        assert image.evaluate("async el => {await el.decode(); return el.naturalWidth}") == 640
        assert not errors, errors
    finally:
        context.close()
        def cleanup():
            get_user_model().objects.filter(email=address).delete()
            EmailCode.objects.filter(address=address).delete()
            CachedThumbnail.objects.filter(pk=cover_version(repository)).delete()
            connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(cleanup).result()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--cpu", type=int, default=4)
    parser.add_argument("--browser", default=os.environ.get("CHROMIUM_PATH"))
    args = parser.parse_args()
    if args.repeats < 1 or args.cpu < 1:
        parser.error("--repeats and --cpu must be positive")
    db = settings.DATABASES["default"]
    if settings.PRODUCTION or db["HOST"] not in {"127.0.0.1", "::1", "localhost"} or not db["NAME"].startswith("perf_"):
        raise SystemExit("Use a local perf_* database.")
    data = image_bytes()

    def provider(url, *args, **kwargs):
        time.sleep(0.08)
        if url.startswith("https://github.com/"):
            return b'<meta property="og:image" content="https://repository-images.githubusercontent.com/1/banner">'
        return data

    with override_settings(QUEUE_EMAIL=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"), \
            patch("projects.covers.download", provider), sync_playwright() as pw:
        server = ThreadedWSGIServer(("127.0.0.1", 0), QuietHandler)
        server.set_app(StaticFilesHandler(get_wsgi_application()))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        browser = pw.chromium.launch(executable_path=args.browser)
        try:
            samples = [visit(browser, f"http://127.0.0.1:{server.server_port}", data, args.cpu)
                       for _ in range(args.repeats)]
            print(json.dumps({"median": {key: statistics.median(row[key] for row in samples) for key in samples[0]},
                              "samples": samples}, indent=2))
        finally:
            browser.close()
            server.shutdown()
            server.server_close()
