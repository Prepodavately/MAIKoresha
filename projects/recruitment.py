from collections import Counter

from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q

from club.models import Contribution, LinkedAccount, Membership, Project
from .covers import attach_cached_covers
from .models import TeamOpening


def published_projects():
    return Project.objects.filter(owner__member__is_active=True, owner__member__user__is_active=True).select_related(
        "owner__member", "cover").defer("cover__image")


def member_projects(member):
    credit = Contribution.objects.filter(
        project_id=OuterRef("pk"), profile__member=member, profile__member__is_active=True,
        profile__member__user__is_active=True,
    )
    return published_projects().filter(Q(owner__member=member) | Exists(credit))


def author_links(path):
    return Prefetch(path, queryset=LinkedAccount.objects.only("member_id", "provider", "url"))


def project_cards(member):
    roles = TeamOpening.objects.filter(closed=False).prefetch_related("skills").order_by("pk")
    team = Contribution.objects.filter(project_id=OuterRef("pk"), profile__member=member)
    return published_projects().annotate(on_team=Exists(team)).prefetch_related(
        author_links("owner__member__linked_accounts"), Prefetch("openings", queryset=roles, to_attr="open_roles"),
    )


def attach_project_cards(profiles, member):
    """Share the same project card between its owner and its contributors."""
    by_project = {}
    people = {}
    for profile in profiles:
        people[profile.pk] = profile
        profile.preview_projects = []
        for credit in profile.contributions.all():
            by_project.setdefault(credit.project_id, set()).add(profile.pk)
    projects = list(project_cards(member).filter(Q(owner_id__in=people) | Q(pk__in=by_project)).order_by("-pk"))
    attach_cached_covers(projects)
    for project in sorted(projects, key=lambda item: not item.open_roles):
        participants = by_project.get(project.pk, set()) | {project.owner_id}
        for pk in participants & people.keys():
            people[pk].preview_projects.append(project)
    return projects


def attach_project_counts(profiles):
    """Count each visible project once, including legacy owners without a credit."""
    ids = [profile.pk for profile in profiles]
    owned = published_projects().filter(owner_id__in=ids)
    credits = Contribution.objects.filter(profile_id__in=ids, project__in=published_projects()).exclude(
        profile_id=F("project__owner_id")
    )
    counts = Counter(dict(owned.order_by().values_list("owner_id").annotate(total=Count("pk"))))
    counts.update(dict(credits.order_by().values_list("profile_id").annotate(total=Count("pk"))))
    for profile in profiles:
        profile.project_count = counts[profile.pk]


def notice_roles(member):
    if member.project_alerts == Membership.ProjectAlerts.OFF:
        return TeamOpening.objects.none()
    roles = TeamOpening.objects.filter(closed=False, project__in=published_projects()).exclude(
        project__owner__member=member,
    ).exclude(project__contributions__profile__member=member)
    if member.project_alerts == Membership.ProjectAlerts.MATCH:
        roles = roles.filter(skills__profile__member=member).distinct()
    return roles


def recruitment_feed(member):
    roles = notice_roles(member).select_related("project__owner__member", "project__cover").defer("project__cover__image").prefetch_related(
        "skills", author_links("project__owner__member__linked_accounts"),
    )
    limit = 8
    latest = list(roles.order_by("-pk")[:limit + 1])
    attach_cached_covers(role.project for role in latest)
    unread = sum(role.pk > member.last_seen_opening_id for role in latest)
    return {
        "member": member, "team_notices": [(role.project, role) for role in latest[:limit]],
        "has_more_notices": len(latest) > limit, "unread": f"{limit}+" if unread > limit else unread,
        "latest_opening": latest[0].pk if latest else 0,
    }
