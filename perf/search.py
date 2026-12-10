"""Time authenticated reads on the checkout in the current directory and its local fixture."""
import argparse
import json
import os
import sys
from pathlib import Path
from statistics import median
from time import perf_counter

sys.path.insert(0, str(Path.cwd()))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.conf import settings
from django.db import connection
from django.test import Client
from django.urls import reverse

from club.models import Profile, Project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--plans", type=Path, help="directory for the slowest SELECT plan per endpoint")
    parser.add_argument("--username", default="demo-misha")
    args = parser.parse_args()
    db = settings.DATABASES["default"]
    if settings.PRODUCTION or db.get("HOST", "") not in ("", "localhost", "127.0.0.1", "::1"):
        parser.error("Use a local development fixture.")
    if args.repeats < 1:
        parser.error("Choose at least one sample.")
    profile = Profile.objects.select_related("member__user").get(member__user__username=args.username)
    project = Project.objects.filter(owner__member__is_active=True, owner__member__user__is_active=True).exclude(
        owner=profile).order_by("pk").first()
    if not project:
        parser.error("The fixture must include another member's project.")
    name = "Александр"
    group = "М8О-101БВ-26"
    skills = ["frontend", "react"]
    client = Client(HTTP_HOST="localhost")
    client.force_login(profile.member.user)
    owner_client = Client(HTTP_HOST="localhost")
    owner_client.force_login(project.owner.member.user)
    print(json.dumps({"profiles": Profile.objects.count(), "projects": Project.objects.count(),
                      "viewer": args.username, "profile": project.owner_id, "project": project.pk,
                      "name": name, "group": group, "skills": skills, "samples": args.repeats}, ensure_ascii=False))
    cases = [
        ("login", reverse("login"), {}, False),
        ("home", reverse("home"), {}, False),
        ("initial_sky", reverse("initial_sky"), {}, False),
        ("directory", reverse("directory"), {"batch": 1}, True),
        ("directory_group", reverse("directory"), {"group": group, "batch": 1}, True),
        ("map_name", reverse("home"), {"q": name}, True),
        ("map_group", reverse("home"), {"group": group}, True),
        ("map_skills", reverse("home"), {"skill": skills}, True),
        ("directory_skills", reverse("directory"), {"skill": skills}, True),
        ("company", reverse("directory"), {"company": "Яндекс"}, True),
        ("seeking", reverse("directory"), {"seeking": "project"}, True),
        ("empty", reverse("home"), {"q": "zz_нет_участника"}, True),
        ("profile", reverse("person", args=[project.owner_id]), {}, False),
        ("gallery", reverse("projects:index"), {}, False),
        ("project", reverse("projects:detail", args=[project.pk]), {}, False),
        ("project_owner", reverse("projects:detail", args=[project.pk]), {}, False),
    ]
    for label, url, params, fragment in cases:
        headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if fragment else {}
        if fragment and url == reverse("directory"):
            params = {**params, "previews": "defer"}
        samples = []
        slowest = None

        def capture(execute, sql, sql_params, many, context):
            nonlocal slowest
            start = perf_counter()
            result = execute(sql, sql_params, many, context)
            elapsed = (perf_counter() - start) * 1000
            queries.append(elapsed)
            if sql.startswith("SELECT") and (slowest is None or elapsed > slowest[0]):
                slowest = elapsed, sql, sql_params
            return result

        visitor = Client(HTTP_HOST="localhost") if label == "login" else (
            owner_client if label == "project_owner" else client
        )
        for i in range(1 + args.repeats):
            queries = []
            with connection.execute_wrapper(capture):
                start = perf_counter()
                response = visitor.get(url, params, **headers)
                total_ms = (perf_counter() - start) * 1000
            if response.status_code != 200:
                raise RuntimeError(f"{label} returned {response.status_code}")
            if i:
                samples.append((total_ms, sum(queries), len(queries), len(response.content)))
            else:
                first_ms = total_ms
        metrics = dict(zip(("ms", "sql_ms", "queries", "bytes"), (round(median(v), 2) for v in zip(*samples))))
        times = [sample[0] for sample in samples]
        metrics.update(first_ms=round(first_ms, 2), range_ms=[round(min(times), 2), round(max(times), 2)])
        print(json.dumps({"scenario": label, **metrics}), flush=True)
        if args.plans and connection.vendor == "postgresql" and slowest:
            args.plans.mkdir(parents=True, exist_ok=True)
            with connection.cursor() as cursor:
                cursor.execute("EXPLAIN (ANALYZE, BUFFERS) " + slowest[1], slowest[2])
                (args.plans / f"{label}.txt").write_text("\n".join(row[0] for row in cursor), encoding="utf-8")


if __name__ == "__main__":
    main()
