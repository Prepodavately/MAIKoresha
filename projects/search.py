from django.core import signing
from django.db.models import Exists, F, OuterRef, Q, Value
from django.db.models.functions import Replace
from django.utils.dateparse import parse_datetime

from club.apps import Casefold
from club.models import Project, Skill
from .models import TeamOpening


PAGE_SIZE = 24
SORT_OPTIONS = (("date", "По дате добавления"), ("title", "По алфавиту"), ("recruiting", "Сначала с набором"))
CURSOR_SALT = "projects.gallery"


def gallery_page(projects, before, sort):
    if sort == "title":
        projects = projects.annotate(sort_title=Replace(Casefold("title"), Value("ё"), Value("е")))
        ordering = ("sort_title", "pk")
    else:
        ordering = (F("created_at").desc(nulls_last=True), "-pk")
        if sort == "recruiting":
            ordering = ("-has_open_roles", *ordering)

    try:
        cursor = signing.loads(before, salt=CURSOR_SALT) if before else None
    except signing.BadSignature:
        cursor = None

    if cursor and cursor["sort"] == sort:
        pk = cursor["pk"]
        if sort == "title":
            title = cursor["title"]
            projects = projects.filter(Q(sort_title__gt=title) | Q(sort_title=title, pk__gt=pk))
        else:
            stamp = cursor["created_at"]
            after = Q(created_at__isnull=True, pk__lt=pk)
            if stamp:
                date = parse_datetime(stamp)
                after = Q(created_at__lt=date) | Q(created_at=date, pk__lt=pk) | Q(created_at__isnull=True)
            if sort == "recruiting":
                open_roles = cursor["has_open_roles"]
                after &= Q(has_open_roles=open_roles)
                if open_roles:
                    after |= Q(has_open_roles=False)
            projects = projects.filter(after)
    elif sort == "date" and before.isascii() and before.isdecimal() and len(before) <= 19:
        # Existing links used a project ID as the cursor before sorting was added.
        projects = projects.filter(pk__lt=int(before))
    return list(projects.order_by(*ordering)[:PAGE_SIZE + 1])


def gallery_cursor(project, sort):
    return signing.dumps({
        "sort": sort, "pk": project.pk, "title": getattr(project, "sort_title", None),
        "has_open_roles": project.has_open_roles,
        "created_at": project.created_at.isoformat() if project.created_at else None,
    }, salt=CURSOR_SALT)


def gallery_search(projects, params, *, include_choices=True):
    query = params.get("q", "").strip()[:150]
    selected = set(filter(None, params.getlist("skill")))
    recruiting = params.get("recruiting") == "1"
    sort = params.get("sort")
    if sort not in dict(SORT_OPTIONS):
        sort = "date"
    roles = TeamOpening.objects.filter(closed=False)
    stack = Project.technologies.through.objects.all()
    choices = []
    if include_choices:
        # Show all options for this tab, including selected filters that can be removed.
        options = Skill.objects.filter(
            Q(pk__in=projects.values("technologies")) |
            Q(pk__in=roles.filter(project__in=projects).values("skills")) | Q(slug__in=selected)
        )
        choices = sorted(options.values_list("slug", "name"), key=lambda item: item[1].casefold())
    if recruiting:
        projects = projects.filter(pk__in=roles.values("project_id"))
    if selected:
        skill_ids = list(Skill.objects.filter(slug__in=selected).values_list("pk", flat=True))
        if len(skill_ids) != len(selected):
            projects = projects.none()
        else:
            # A project matches when none of the requested skills is missing from both sources.
            project_id = OuterRef(OuterRef("pk"))
            missing = Skill.objects.filter(pk__in=skill_ids).exclude(
                Exists(stack.filter(project_id=project_id, skill_id=OuterRef("pk"))) |
                Exists(roles.filter(project_id=project_id, skills=OuterRef("pk")))
            )
            projects = projects.filter(~Exists(missing))
    for word in dict.fromkeys(query.casefold().split()):
        skills = Skill.objects.filter(Q(name__casefold__contains=word) | Q(slug__casefold__contains=word))
        matching_roles = roles.filter(Q(role__casefold__contains=word) | Q(skills__in=skills))
        projects = projects.filter(Q(title__casefold__contains=word) | Q(description__casefold__contains=word) |
                                   Q(owner__name__casefold__contains=word) | Q(owner__study_group__casefold__contains=word) |
                                   Q(pk__in=stack.filter(skill__in=skills).values("project_id")) |
                                   Q(pk__in=matching_roles.values("project_id")))

    count = projects.count()
    projects = projects.annotate(has_open_roles=Exists(roles.filter(project_id=OuterRef("pk"))))
    page = gallery_page(projects, params.get("before", ""), sort)
    next_query = ""
    if len(page) > PAGE_SIZE:
        page.pop()
        following = params.copy()
        following["before"] = gallery_cursor(page[-1], sort)
        next_query = following.urlencode()
    filtered = bool(query or selected or recruiting)
    return {
        "projects": page, "project_count": count, "next_query": next_query, "project_query": query,
        "selected": selected, "recruiting": recruiting, "skill_options": choices,
        "filtered": filtered, "search_open": params.get("search") != "0" and (filtered or "search" in params),
        "gallery_sort": sort, "sort_options": SORT_OPTIONS,
    }
