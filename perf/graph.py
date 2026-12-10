"""Reproduce the weighted path benchmarks on a local development database."""
import argparse
import json
import os
import subprocess
from hashlib import sha256
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter
from unittest.mock import patch

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from club import views
from club.models import Contribution, Membership, Profile, Project


@transaction.atomic
def seed(depth=3, label="perf-graph"):
    # 1 → 3 → 3 → 3 → mediator → target. Every adjacent pair shares a project.
    # One private fixture group lets the origin open the map without adding group edges.
    people = []
    for i in range(3 * depth + 3):
        user, _ = get_user_model().objects.get_or_create(username=f"{label}-{i}")
        member, _ = Membership.objects.get_or_create(user=user, defaults={"is_active": True})
        person, _ = Profile.objects.get_or_create(member=member, defaults={"name": f"Граф {i:02}"})
        if i == 0 and label == "perf-graph" and not person.study_group:
            person.study_group = "М99О-599БВ-26"
            person.save(update_fields=["study_group"])
        people.append(person)
    layers = [[0]] + [range(3 * i + 1, 3 * i + 4) for i in range(depth)] + [[len(people) - 2], [len(people) - 1]]
    for previous, following in zip(layers, layers[1:]):
        for a in previous:
            for b in following:
                project, _ = Project.objects.get_or_create(owner=people[a], title=f"Граф {a}–{b}")
                Contribution.objects.get_or_create(project=project, profile=people[b])
    return people


def graph_people():
    return [Profile.objects.select_related("member__user").get(member__user__username=f"perf-graph-{i}")
            for i in (0, 1, 10, 11)]


def scenarios(neighbour, mediator, target):
    to = {"mode": "to", "distance": 12, "person": target.pk}
    return {
        "from": {"mode": "from", "distance": 3},
        "via": {"mode": "via", "distance": 5, "person": mediator.pk},
        "to_neighbour": {"mode": "to", "distance": 12, "person": neighbour.pk},
        "to": to,
        "variants_1": {**to, "variant_target": target.pk, "after": 0},
        "variants_2": {**to, "variant_target": target.pk, "after": 18},
    }


def roster_scenarios():
    origin = Profile.objects.get(member__user__username="demo-misha")
    mediator = Profile.objects.get(member__user__username="demo-roster-м8о-103б-26-медведев-максим")
    target = Profile.objects.get(member__user__username="demo-mentor-ян-мелехов-демо")
    return origin, {
        "roster_from": {"mode": "from", "distance": 4},
        "roster_via": {"mode": "via", "distance": 4, "person": mediator.pk},
        "roster_to": {"mode": "to", "distance": 12, "person": target.pk},
    }


def measure(client, params, statements=None):
    timings = {"queries": 0, "sql_ms": 0.0}

    def sql(execute, sql, args, many, context):
        start = perf_counter()
        try:
            return execute(sql, args, many, context)
        finally:
            elapsed = (perf_counter() - start) * 1000
            timings["sql_ms"] += elapsed
            timings["queries"] += 1
            if statements is not None and sql.lstrip().upper().startswith("SELECT"):
                statements.append((elapsed, sql, args))

    def phase(fn, key):
        def timed(*args, **kwargs):
            start = perf_counter()
            prior_sql = timings["sql_ms"]
            result = fn(*args, **kwargs)
            timings[key] = (perf_counter() - start) * 1000 - (timings["sql_ms"] - prior_sql)
            return result
        return timed

    with connection.execute_wrapper(sql), patch.object(
            views, "find_connections", phase(views.find_connections, "graph_non_sql_ms")), patch.object(
            views, "path_page", phase(views.path_page, "details_non_sql_ms")):
        start = perf_counter()
        response = client.get(reverse("map_connections"), params)
        timings["request_ms"] = (perf_counter() - start) * 1000
    assert response.status_code == 200
    data = response.json()
    timings.update(bytes=len(response.content), routes=len(data["routes"]))
    return timings, data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--seed", action="store_true", help="Add the reproducible graph fixture")
    mode.add_argument("--browser", action="store_true", help="Use Playwright against PERF_ORIGIN")
    mode.add_argument("--roster", action="store_true", help="Use the demo account and its actual club routes")
    mode.add_argument("--stress-via", action="store_true", help="Measure 729 prefixes in a rolled-back fixture transaction")
    parser.add_argument("--explain", action="store_true", help="Also print the slowest warm-up SELECT plan per mode")
    parser.add_argument("--repeats", type=int, default=7)
    args = parser.parse_args()
    if settings.PRODUCTION or connection.settings_dict.get("HOST") not in {"", "localhost", "127.0.0.1", "::1"}:
        parser.error("Use a local development database.")
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    if args.explain and connection.vendor != "postgresql":
        parser.error("--explain requires PostgreSQL")
    if args.seed:
        seed()
        return
    if args.stress_via:
        with transaction.atomic():
            people = seed(depth=6, label="perf-via-stress")
            selections = {"via_729": {"mode": "via", "distance": 8, "person": people[-2].pk}}
            benchmark(people[0], selections, args)
            transaction.set_rollback(True)
        return
    if args.roster:
        origin, selections = roster_scenarios()
    else:
        origin, neighbour, mediator, target = graph_people()
        selections = scenarios(neighbour, mediator, target)
    benchmark(origin, selections, args)


def benchmark(origin, selections, args):
    client = Client(HTTP_HOST="localhost")
    client.force_login(origin.member.user)
    if args.browser:
        subprocess.run(["node", str(Path(__file__).with_name("graph-browser.cjs"))], check=True,
                       env={**os.environ, "PERF_SESSION": client.session.session_key,
                            "PERF_COOKIE_NAME": settings.SESSION_COOKIE_NAME, "PERF_REPEATS": str(args.repeats)})
        return
    results = {}
    for name, params in selections.items():
        statements = [] if args.explain else None
        _, warm = measure(client, params, statements)
        if name == "to":
            assert warm["routes"][0]["path_count"] == "27"
        runs = [measure(client, params)[0] for _ in range(args.repeats)]
        results[name] = {key: round(median(row[key] for row in runs), 2) for key in runs[0]}
        if len(runs) >= 4:
            quartiles = quantiles([row["request_ms"] for row in runs], method="inclusive")
            results[name]["request_q1_q3_ms"] = [round(quartiles[i], 2) for i in (0, 2)]
        results[name]["response_sha256"] = sha256(json.dumps(warm, sort_keys=True).encode()).hexdigest()
        if statements:
            _, query, parameters = max(statements, key=lambda row: row[0])
            with connection.cursor() as cursor:
                cursor.execute("EXPLAIN (ANALYZE, BUFFERS) " + query, parameters)
                results[name]["plan"] = [row[0] for row in cursor.fetchall()]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
