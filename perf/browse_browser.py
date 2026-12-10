"""Time a filtered map → directory → map round trip on a running local demo."""
import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlencode, urlsplit

sys.path.insert(0, str(Path.cwd()))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client
from playwright.sync_api import sync_playwright


def round_trip(browser, origin, cookie):
    with browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                             is_mobile=True, has_touch=True, locale="ru-RU") as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(origin + "/login/")
        page.locator("#id_email").wait_for()
        login = page.evaluate("performance.getEntriesByType('navigation')[0].domContentLoadedEventEnd")
        context.add_cookies([cookie])
        group = "М8О-101БВ-26"
        page.goto(origin + "/?" + urlencode({"group": group, "search": 0}))
        page.locator(".map-star.self").wait_for()
        page.wait_for_function("""() => document.querySelector('#catalog-results .result-count') &&
            !document.querySelector('#catalog-results[aria-busy]')""")
        results = {"login_dom_ms": login}
        for name, link, ready in (
            ("directory", "#nav-directory", ".directory-content:not([hidden]) .person-card"),
            ("map", "nav [data-people-view]", ".observatory:not([hidden]) .map-star.self"),
            ("directory_repeat", "#nav-directory", ".directory-content:not([hidden]) .person-card"),
        ):
            page.evaluate("""selector => {
                window.switchResult = null;
                document.addEventListener('click', () => {
                    performance.clearResourceTimings();
                    const start = performance.now();
                    function frame() {
                        if (!document.querySelector(selector)?.getClientRects().length) return requestAnimationFrame(frame);
                        window.switchResult = {ms: performance.now() - start,
                            fetches: performance.getEntriesByType('resource').filter(r => r.initiatorType === 'fetch').length};
                    }
                    requestAnimationFrame(frame);
                }, {once: true, capture: true});
            }""", ready)
            page.locator(link).first.tap()
            results[name] = page.wait_for_function("window.switchResult").json_value()
            assert page.evaluate("new URL(location.href).searchParams.get('group')") == group
        summary = page.locator("#directory-results .project-peek summary").first
        summary.evaluate("""el => el.addEventListener('click', () => {
            const start = performance.now(), details = el.closest('details');
            function frame() {
                if (!details.open || !details.querySelector('.compact-project')) return requestAnimationFrame(frame);
                window.previewTime = performance.now() - start;
            }
            requestAnimationFrame(frame);
        }, {once: true})""")
        summary.tap()
        page.wait_for_function("window.previewTime !== undefined")
        results["preview_ms"] = page.evaluate("window.previewTime")
        page.goto(origin)
        page.locator(".map-star.self").wait_for()
        page.locator("#club-search").evaluate("""el => el.addEventListener('click', () => {
            performance.clearResourceTimings();
            const start = performance.now();
            function frame() {
                const list = document.querySelector('#catalog-results');
                if (!list.querySelector('.result-count') || list.hasAttribute('aria-busy')) return requestAnimationFrame(frame);
                const batches = performance.getEntriesByType('resource').filter(entry => {
                    const url = new URL(entry.name);
                    return url.pathname === '/' && url.searchParams.has('batch');
                });
                window.listCost = {ms: performance.now() - start, requests: batches.length,
                    bytes: batches.reduce((n, entry) => n + entry.encodedBodySize, 0),
                    rows: list.querySelectorAll('li[data-person]').length};
            }
            requestAnimationFrame(frame);
        }, {once: true, capture: true})""")
        page.locator("#club-search").tap()
        results["unfiltered_list"] = page.wait_for_function("window.listCost").json_value()
        assert not errors, errors
        return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("chromium", "webkit"), default="chromium")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    origin = os.environ["PERF_ORIGIN"].rstrip("/")
    db = settings.DATABASES["default"]
    if (args.repeats < 1 or settings.PRODUCTION or not settings.DEMO_MODE or
            urlsplit(origin).hostname not in ("localhost", "127.0.0.1", "::1") or
            db["HOST"] not in ("localhost", "127.0.0.1", "::1") or not db["NAME"].startswith("perf_")):
        parser.error("Use a local perf_* demo database and loopback HTTP server")
    client = Client()
    client.force_login(get_user_model().objects.get(username="demo-misha"))
    cookie = {"name": settings.SESSION_COOKIE_NAME, "value": client.session.session_key, "url": origin}
    try:
        with sync_playwright() as pw:
            options = {"channel": os.getenv("PERF_BROWSER_CHANNEL")} if args.engine == "chromium" else {}
            with pw[args.engine].launch(**options) as browser:
                print(json.dumps({"engine": args.engine, "version": browser.version,
                                  "runs": [round_trip(browser, origin, cookie) for _ in range(args.repeats)]}))
    finally:
        client.logout()


if __name__ == "__main__":
    main()
