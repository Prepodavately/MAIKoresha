from django.core.paginator import Paginator
from django.db.models import Aggregate, Count, Exists, Func, IntegerField, OuterRef, Prefetch, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.db.models.fields.json import KT
from django.utils import timezone

from projects.models import TeamOpening
from .companies import directory
from .experience import month_index, total_months
from .groups import parse_group
from .models import Contribution, LinkedAccount, Profile, Project, Skill, WorkExperience


EXPERIENCE = {
    "none": ("Опыт пока не указан", 0, 0),
    "junior": ("До года", 1, 11),
    "middle": ("От года до 3 лет", 12, 35),
    "senior": ("От 3 лет", 36, None),
}
SEEKING_FILTERS = [("internship", "Ищут стажировку"), ("job", "Ищут работу"), ("project", "Ищут команду")]


def people_params(params):
    """Translate saved links from the two former select controls."""
    params = params.copy()
    old_status = params.pop("opportunity", [])
    for status in old_status:
        if status:
            params.appendlist("seeking", status)
    availability = params.pop("availability", [])
    if "seeking" in availability:
        if any(value and value != "project" for value in params.getlist("seeking")):
            params["team"] = "seeking"
        elif "project" not in params.getlist("seeking"):
            params.appendlist("seeking", "project")
    elif "recruiting" in availability:
        params["recruiting"] = "1"
    elif "either" in availability:
        params["team"] = "either"
    return params


def work_conditions(params):
    company = params.get("company", "").strip()[:150]
    period = params.get("period") or ("current" if company else "any")
    role = params.get("role", "").strip()[:120]
    conditions = {}
    if company:
        conditions["company_key"] = directory().key(company)
    if period in ("current", "past"):
        conditions["is_current"] = period == "current"
    if role:
        conditions["role__casefold__contains"] = role.casefold()
    for field in ("can_tell", "can_refer"):
        if params.get(field) == "1":
            conditions[field] = True
    return conditions


def public_jobs():
    return WorkExperience.objects.filter(is_visible=True)


def open_roles():
    return TeamOpening.objects.filter(project__owner_id=OuterRef("pk"), closed=False)


def with_careers(people, conditions=None):
    jobs = public_jobs()
    if conditions:
        jobs = jobs.annotate(matches_work=Q(**conditions))
    return people.annotate(recruiting_project_id=Subquery(
        open_roles().order_by("project_id").values("project_id")[:1]
    )).prefetch_related(Prefetch("jobs", queryset=jobs, to_attr="public_jobs"))


def profile_relations():
    links = LinkedAccount.objects.only("member_id", "provider", "url").annotate(photo_value=KT("details__photo"))
    return "skills", Prefetch("member__linked_accounts", queryset=links)


def published_profiles(*, include_credits=True):
    credits = Contribution.objects.filter(project__owner__member__is_active=True, project__owner__member__user__is_active=True)
    people = Profile.objects.active().select_related("member").prefetch_related(*profile_relations())
    if include_credits:
        people = people.prefetch_related(Prefetch("contributions", queryset=credits))
    return people


PAGE_SIZE = 36


def filter_words(people, words):
    for word in dict.fromkeys(words):
        jobs = public_jobs().filter(profile_id=OuterRef("pk")).filter(
            Q(role__casefold__contains=word) | Q(organization__casefold__contains=word)
            | Q(description__casefold__contains=word) | Q(company_key__in=directory().matching(word))
        )
        skills = Skill.objects.filter(profile=OuterRef("pk"), name__casefold__contains=word)
        credits = Contribution.objects.filter(profile_id=OuterRef("pk"), project__title__casefold__contains=word,
            project__owner__member__is_active=True, project__owner__member__user__is_active=True)
        people = people.filter(Q(name__casefold__contains=word) | Q(study_group__casefold__contains=word) | Q(desired_role__casefold__contains=word)
                               | Exists(jobs) | Exists(skills) | Exists(credits))
    return people


def filter_experience(people, level, today):
    _, minimum, maximum = EXPERIENCE[level]
    jobs = public_jobs().filter(profile_id=OuterRef("pk"))
    if level == "none":
        return people.filter(~Exists(jobs))
    jobs = jobs.filter(start__isnull=False).filter(Q(is_current=True) | Q(end__isnull=False)).order_by().values("profile_id").annotate(
        months=Aggregate("start", Coalesce("end", Value(today)), function="club_work_months", output_field=IntegerField()),
    )
    people = people.alias(months=Coalesce(Subquery(jobs.values("months")), 0)).filter(months__gte=minimum)
    return people if maximum is None else people.filter(months__lte=maximum)


def search_context(params, *, include_matches=True, member=None, apply_lens=True, include_choices=True, include_credits=False):
    params = people_params(params)
    selected = set(filter(None, params.getlist("skill")))
    query = params.get("q", "").strip()[:150]
    query_group = parse_group(query)
    words = (query_group.code if query_group else query).casefold().split()
    level = params.get("experience", "")
    seeking = set(params.getlist("seeking")) & dict(SEEKING_FILTERS).keys()
    recruiting = params.get("recruiting") == "1"
    either = params.get("team") == "either"
    seeks_team = params.get("team") == "seeking"
    work = work_conditions(params)
    group = " ".join(params.get("group", "").split())
    selected_group = parse_group(group)
    if selected_group:
        group = selected_group.code
    institute = params.get("institute", "")
    program = params.get("program", "")
    admission = params.get("admission", "")
    institutes, programs, admissions = set(), {}, set()
    year = params.get("year", "")
    groups = {}
    people = published_profiles(include_credits=include_credits)
    eligible_groups = []
    raw_groups = ()
    if include_choices or group or institute or program or admission:
        raw_groups = people.order_by().values_list("study_group", flat=True).distinct()
    for raw in raw_groups:
        info = parse_group(raw)
        name = info.code if info else " ".join(raw.split())
        if info:
            institutes.add(info.institute)
            programs[info.program] = info.education
            admissions.add(info.admission_year)
        if name:
            groups.setdefault(name.casefold(), name)
        if ((not group or group.casefold() == name.casefold())
                and (not institute or info and institute == str(info.institute))
                and (not admission or info and admission == str(info.admission_year))
                and (not program or info and program == info.program)):
            eligible_groups.append(raw)
    if group or institute or program or admission:
        people = people.filter(study_group__in=eligible_groups)
    if year:
        if year not in {"1", "2", "3", "4", "5", "6"}:
            people = people.none()
        else:
            people = people.alias(course=Func("study_group", "study_year", function="club_study_course",
                                               output_field=IntegerField())).filter(course=int(year), is_graduate=False)
    if seeking:
        choices = Q()
        for key in seeking:
            choices |= Q(**{"seeks_" + key: True})
        people = people.filter(choices)
    if recruiting:
        people = people.filter(Exists(open_roles()))
    if either:
        people = people.filter(Q(seeks_project=True) | Exists(open_roles()))
    if seeks_team:
        people = people.filter(seeks_project=True)
    if work:
        people = people.filter(Exists(public_jobs().filter(profile_id=OuterRef("pk"), **work)))
    if selected:
        membership = Profile.skills.through.objects.filter(skill__slug__in=selected).values("profile_id")
        people = people.filter(pk__in=membership.annotate(n=Count("pk")).filter(n=len(selected)).values("profile_id"))
    today = timezone.localdate()
    if level in EXPERIENCE:
        people = filter_experience(people, level, today)
    people = filter_words(people, words)
    lens = params.get("lens", "projects" if params.get("project") else "overview")
    if lens not in {"overview", "projects", "connections"}:
        lens = "overview"
    if apply_lens and lens == "projects" and params.get("project"):
        from projects.recruitment import published_projects
        project_id = params["project"]
        projects = published_projects().filter(pk=int(project_id)) if project_id.isascii() and project_id.isdecimal() and len(project_id) <= 18 else Project.objects.none()
        people = people.filter(Q(owned_projects__in=projects) | Q(contributions__project__in=projects)).distinct()
    # The initial map HTML needs the selected controls. Its results arrive as a fragment.
    if apply_lens and include_matches and lens == "connections":
        from .map_connections import browse_connections
        routes, _, _ = browse_connections(params, member)
        people = people.filter(pk__in=[path[-1] for _, _, path in routes])
    page = None
    if include_matches:
        rows = with_careers(people, work)
        batch = params.get("batch")
        if batch in (None, "1"):
            first = list(rows[:PAGE_SIZE])
            # A short first page already tells us the exact count, without repeating the search.
            paginator = Paginator(first if len(first) < PAGE_SIZE else rows, PAGE_SIZE)
            page = paginator.page(1)
            page.object_list = first
        else:
            page = Paginator(rows, PAGE_SIZE).get_page(batch)
    matches = []
    for person in page or ():
        months = total_months((month_index(job.start), month_index(job.end or today)) for job in person.public_jobs
                              if job.start and (job.end or job.is_current))
        matches.append({"person": person, "months": months, "job": person.current_job,
                        "map_avatar": person.map_avatar_for(member)})
    return {
        "matches": matches, "page": page, "selected": selected, "skills": Skill.objects.order_by("category", "name"),
        "seeking": seeking, "seeking_options": SEEKING_FILTERS, "recruiting": recruiting, "either": either, "seeks_team": seeks_team,
        "company": directory().by_id.get(work.get("company_key"), {}).get("name", params.get("company", "")),
        "period": params.get("period") or ("current" if "company_key" in work else ""),
        "role_query": params.get("role", ""), "can_tell": work.get("can_tell"), "can_refer": work.get("can_refer"),
        "query": query, "level": level, "levels": [(key, value[0]) for key, value in EXPERIENCE.items()],
        "group": groups.get(group.casefold(), group), "study_groups": sorted(groups.values(), key=str.casefold),
        "year": year, "study_years": [str(n) for n, _ in Profile._meta.get_field("study_year").choices],
        "institute": institute, "institutes": [str(n) for n in sorted(institutes)],
        "program": program, "programs": sorted(programs.items()),
        "admission": admission, "admissions": [str(n) for n in sorted(admissions, reverse=True)],
        "lens": lens, "project": params.get("project", ""), "people_queryset": people,
        "filtered": bool(selected or query or level or seeking or recruiting or either or seeks_team or work or group or year or institute or program or admission
                         or apply_lens and (lens == "connections" or lens == "projects" and params.get("project"))),
    }
