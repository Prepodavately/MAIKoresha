"""Lightweight topology and keyset pages for the club map."""
from collections import defaultdict
from math import ceil, cos, sin, sqrt, hypot
from random import Random

from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import CharField, Count, Exists, Func, OuterRef, Q, prefetch_related_objects
from django.urls import reverse

from projects.models import TeamOpening
from projects.recruitment import published_projects
from .groups import cohort, legacy_map_label, parse_group
from .models import Profile
from .search import profile_relations

BATCH = 18


class MapJSONEncoder(DjangoJSONEncoder):
    """Keep Cyrillic labels in UTF-8 for both embedded JSON and region pages."""
    def __init__(self, *args, **kwargs):
        kwargs.update(ensure_ascii=False, separators=(",", ":"))
        super().__init__(*args, **kwargs)


def map_profiles():
    return Profile.objects.active().alias(
        cohort_id=Func("study_group", "study_year", "is_graduate", "graduation_year",
                       function="club_map_cohort", output_field=CharField())
    ).select_related("member").prefetch_related(*profile_relations())


def region(profile):
    return cohort(profile.study_group, profile.study_year, profile.is_graduate, profile.graduation_year)


def cohort_profiles(key):
    galaxy, separator, label = key.partition(":")
    profiles = map_profiles()
    if not separator:
        return profiles.none()
    if galaxy == "alumni":
        if label and not (label.isascii() and label.isdecimal() and len(label) == 4):
            return profiles.none()
        return profiles.filter(is_graduate=True, graduation_year=int(label) if label else None)
    profiles = profiles.filter(is_graduate=False)
    if label:
        profiles = profiles.filter(study_group=label)
    return profiles.filter(cohort_id=key)


def star(profile, member):
    return {"id": profile.pk, "name": profile.name, "group": profile.study_group, "region": region(profile),
            "self": profile.member_id == member.pk, "url": reverse("person", args=[profile.pk]),
            "skills": [skill.name for skill in profile.skills.all()],
            "avatar": profile.map_avatar_for(member),
            "available": profile.seeks_project}


def page(query, member, after=0):
    rows = list(query.filter(pk__gt=after).order_by("pk")[:BATCH + 1])
    return {"people": [star(profile, member) for profile in rows[:BATCH]],
            "after": rows[BATCH - 1].pk if len(rows) > BATCH else None}


def topology():
    counts = defaultdict(int)
    for group, course, graduate, year, n in map_profiles().order_by().values_list(
            "study_group", "study_year", "is_graduate", "graduation_year").annotate(total=Count("pk")):
        counts[cohort(group, course, graduate, year)] += n
    galaxies = {key: [] for key in ("1", "2", "alumni")}
    for key, count in sorted(counts.items()):
        galaxy, raw = key.split(":", 1)
        if galaxy == "alumni":
            label = f"Выпускник {raw}" if raw else "Год выпуска не указан"
        else:
            info = parse_group(raw)
            label = info.map_label if info else legacy_map_label(raw) or raw or "Группа не указана"
        galaxies.setdefault(galaxy, []).append(dict(id=key, label=label, full=label if galaxy == "alumni" else raw or label, count=count,
                                                    r=ceil(54 + 36 * sqrt(count))))
    order = sorted(galaxies, key=lambda g: int(g) if g.isdigit() else 8 if g == "unknown" else 9)
    boxes = []
    placed = []
    for i, key in enumerate(order):
        clusters = galaxies[key]
        rng = Random("club-sky:" + key)
        local = []
        for j, cluster in enumerate(clusters):
            # A compact, irregular cloud. The small overlap softens its edges.
            angle = j * 2.39996323 + rng.uniform(-.35, .35)
            distance = 0 if not local else cluster["r"]
            x, y = distance * cos(angle), distance * sin(angle)
            while any(hypot(x - c["x"], y - c["y"]) < .82 * (cluster["r"] + c["r"]) for c in local):
                distance += 14
                x, y = distance * cos(angle), distance * sin(angle)
            cluster.update(x=x, y=y, stretch=rng.uniform(.8, 1.18), tilt=rng.uniform(-.6, .6))
            local.append(cluster)
        # Keep the first two courses beside each other, with interleaved outskirts.
        direction = 0 if i == 1 else (i - 1) * 2.15
        dx = dy = 0
        if placed:
            anchor = max(placed, key=lambda c: c["x"] * cos(direction) + c["y"] * sin(direction) + c["r"])
            first = clusters[0] if clusters else {"r": 90}
            distance = .82 * (anchor["r"] + first["r"])
            dx, dy = anchor["x"] + distance * cos(direction), anchor["y"] + distance * sin(direction)
            while any(hypot(c["x"] + dx - other["x"], c["y"] + dy - other["y"]) <
                      .68 * (c["r"] + other["r"]) for c in clusters for other in placed):
                distance += 16
                dx, dy = anchor["x"] + distance * cos(direction), anchor["y"] + distance * sin(direction)
        for cluster in clusters:
            cluster["x"] += dx
            cluster["y"] += dy
        placed.extend(clusters or [{"x": dx, "y": dy, "r": 90}])
        left = min((c["x"] - c["r"] * 1.3 for c in clusters), default=dx - 90)
        top = min((c["y"] - c["r"] * 1.3 for c in clusters), default=dy - 90) - 25
        right = max((c["x"] + c["r"] * 1.3 for c in clusters), default=dx + 90)
        bottom = max((c["y"] + c["r"] * 1.3 for c in clusters), default=dy + 90)
        label = "Выпускники" if key == "alumni" else "Курс не указан" if key == "unknown" else f"{key} курс"
        boxes.append(dict(id=key, label=label, x=left, y=top, w=right-left, h=bottom-top, clusters=clusters))
    left = min(g["x"] for g in boxes)
    top = min(g["y"] for g in boxes)
    for box in boxes:
        box["x"] -= left
        box["y"] -= top
        for cluster in box["clusters"]:
            cluster["x"] -= left
            cluster["y"] -= top
    return boxes


def first_sky(member):
    own = getattr(member, "profile", None)
    area = region(own) if own else ""
    first = {"people": [], "after": None}
    nearest = area if own and area.partition(":")[2] else None
    if nearest:
        first = page(cohort_profiles(nearest), member)
    if own and all(p["id"] != own.pk for p in first["people"]):
        prefetch_related_objects([own], *profile_relations())
        first["people"].insert(0, star(own, member))
    return {**first, "nearest": nearest, "galaxies": topology()}


def team(projects):
    return map_profiles().filter(Q(owned_projects__in=projects) | Q(contributions__project__in=projects)).distinct()


def works(profile):
    return published_projects().filter(Q(owner=profile) | Q(contributions__profile=profile)).distinct()


def relationships(viewer, selected):
    if not viewer:
        return {"message": "Заполните свой профиль, чтобы увидеть общие проекты и соавторов.", "needs_profile": True}
    if viewer.pk == selected.pk:
        return {"message": "Это ваша звезда. Выберите другого участника, чтобы посмотреть общие связи."}
    mine, theirs = works(viewer), works(selected)
    common = list(theirs.filter(pk__in=mine.values("pk")).order_by("title").values("id", "title")[:8])
    mutual = team(mine).filter(pk__in=team(theirs).values("pk")).exclude(pk__in=[viewer.pk, selected.pk])
    return {"shared": common, "coauthors": list(mutual.order_by("name").values("id", "name")[:8])}


def project_index():
    return published_projects().annotate(recruiting=Exists(
        TeamOpening.objects.filter(project=OuterRef("pk"), closed=False)
    ), region=Func("owner__study_group", "owner__study_year", "owner__is_graduate", "owner__graduation_year",
                   function="club_map_cohort", output_field=CharField())
    ).order_by("title", "pk").values("id", "title", "owner_id", "region", "recruiting")
