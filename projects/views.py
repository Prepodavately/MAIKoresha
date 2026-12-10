from datetime import timedelta
from random import randint
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.vary import vary_on_headers
from django.views.decorators.http import require_GET, require_POST, require_http_methods, require_safe

from club.demo_portfolio import ARCHIVE, COURSE, GRADUATE
from club.models import Contribution, Membership, Profile, Project
from club.thumbnails import digest, private_webp
from club.access import member_only
from .covers import attach_cached_covers, cover_version, repository_thumbnail, repository_url, request_repository_cover
from .forms import TeamMemberForm
from .models import ProjectCover, ProjectDetailImage, ProjectSpotlight, TeamOpening
from .recruitment import member_projects, notice_roles, project_cards, published_projects, recruitment_feed
from .search import SORT_OPTIONS, gallery_search


@member_only
@require_http_methods(["GET", "POST"])
def notices(request, member):
    if request.method == "POST":
        try:
            through = int(request.POST.get("through", ""))
        except ValueError:
            return HttpResponseBadRequest()
        if not 0 < through < 2**63:
            return HttpResponseBadRequest()
        # A stale tab can acknowledge only roles that existed in its snapshot.
        latest = notice_roles(member).filter(pk__lte=through).order_by("-pk").values_list("pk", flat=True).first()
        if latest:
            Membership.objects.filter(pk=member.pk, last_seen_opening_id__lt=latest).update(last_seen_opening_id=latest)
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return HttpResponse(status=204)
        return redirect("home")
    return render(request, "projects/notices.html", recruitment_feed(member))


def featured_projects(projects):
    # Start at a different place in the primary-key index without sorting the whole catalog.
    last = projects.order_by("-pk").values_list("pk", flat=True).first()
    if last is None:
        return []
    start = randint(1, last)
    ordered = projects.order_by("pk")
    featured = list(ordered.filter(pk__gte=start)[:8])
    if len(featured) < 8:
        featured.extend(ordered.filter(pk__lt=start)[:8 - len(featured)])
    attach_cached_covers(featured)
    banners = dict(ProjectSpotlight.objects.filter(project__in=featured).values_list("project_id", "digest"))
    return [(p, reverse("projects:spotlight_image", args=[p.pk, banners[p.pk]]) if p.pk in banners else p.cover_url)
            for p in featured]


@member_only
@require_safe
@vary_on_headers("X-Requested-With")
def gallery(request, member, mine=False):
    if mine and "collection" in request.GET:
        params = request.GET.copy()
        params.pop("collection")
        params.pop("before", None)
        return redirect(reverse("projects:mine", query=params))
    projects = member_projects(member) if mine else published_projects()
    collection = request.GET.get("collection")
    if collection == "recruiting":
        projects = projects.filter(pk__in=TeamOpening.objects.filter(closed=False).values("project_id"))
    elif collection == "recent":
        now = timezone.now()
        projects = projects.filter(created_at__range=(now - timedelta(days=7), now))
    else:
        collection = ""
    requested = request.headers.get("X-Requested-With")
    fragment = requested == "XMLHttpRequest"
    context = gallery_search(projects, request.GET, include_choices=not fragment)
    page = context["projects"]
    if settings.DEMO_MODE:
        graduate_id = Profile.objects.filter(member__user__username=GRADUATE).values_list("pk", flat=True).first()
        for project in page:
            project.public_portfolio = project.owner_id == graduate_id and project.title in (COURSE, ARCHIVE)
            project.archived_portfolio = project.public_portfolio and project.title == ARCHIVE
    attach_cached_covers(page)
    if not (fragment or mine or collection or request.GET.get("before")):
        context["featured_projects"] = featured_projects(projects)
    gallery_url = reverse("projects:mine" if mine else "projects:index")
    filter_options = {}
    if collection:
        filter_options["collection"] = collection
    if context["gallery_sort"] != "date":
        filter_options["sort"] = context["gallery_sort"]
    filters = {**filter_options}
    if context["project_query"]:
        filters["q"] = context["project_query"]
    if context["selected"]:
        filters["skill"] = sorted(context["selected"])
    if context["recruiting"]:
        filters["recruiting"] = "1"
    close_query = urlencode({**filters, **({"search": "0"} if context["filtered"] else {})}, doseq=True)
    context.update(mine=mine, member=member, collection=collection, gallery_url=gallery_url,
                   open_filters_url=gallery_url + "?" + urlencode({"search": "1", **filters}, doseq=True),
                   close_filters_url=gallery_url + ("?" + close_query if close_query else ""),
                   reset_filters_url=gallery_url + "?" + urlencode({"search": "1", **filter_options}))
    template = {"XMLHttpRequest": "projects/gallery_results.html", "ProjectStorefront": "projects/storefront.html"}.get(
        requested, "projects/gallery.html")
    return render(request, template, context)


@member_only
@require_safe
@never_cache
@xframe_options_sameorigin
def creation_preview(request, member, mode):
    if mode not in {"catalog", "detail"}:
        raise Http404
    owner = get_object_or_404(Profile, member=member)
    project = Project(pk=0, owner=owner, title="Название проекта", description="Описание проекта")
    context = {"layout_preview": mode, "project": project, "own": True, "defer_catalog": True}
    if mode == "detail":
        return render(request, "projects/detail.html", context)
    existing = published_projects().order_by("-pk")
    neighbors = list(existing[:2])
    attach_cached_covers(neighbors)
    gallery_url = reverse("projects:index")
    context.update(projects=[project, *neighbors], featured_projects=[(project, "")],
                   gallery_url=gallery_url, open_filters_url=gallery_url + "?search=1", close_filters_url=gallery_url,
                   project_count=existing.count() + 1,
                   gallery_sort="date", sort_options=SORT_OPTIONS)
    return render(request, "projects/gallery.html", context)


@member_only(image=True)
@require_safe
def cover(request, member, pk, version):
    project = get_object_or_404(published_projects(), pk=pk)
    if hasattr(project, "cover") and project.cover.digest == version:
        return private_webp(request, version, lambda: ProjectCover.objects.filter(
            project_id=pk, digest=version).values_list("image", flat=True).first())
    if not hasattr(project, "cover") and project.repository and cover_version(project.repository) == version:
        data = repository_thumbnail(project.repository, existing_only=True)
        if data:
            return private_webp(request, digest(data), data)
        return HttpResponse(status=404)
    raise Http404


@member_only(image=True)
@require_safe
def uploaded_project_image(request, member, pk, version, image_model):
    images = image_model.objects.filter(project__in=published_projects(), project_id=pk, digest=version)
    if not images.exists():
        raise Http404
    return private_webp(request, version, lambda: images.values_list("image", flat=True).first())


@member_only
@require_POST
def refresh_cover(request, member, pk):
    project = get_object_or_404(published_projects(), pk=pk, owner__member=member)
    if not hasattr(project, "cover") and project.repository:
        request_repository_cover(project.repository, refresh=True)
    return redirect("projects:detail", pk=pk)


@member_only
@vary_on_headers("X-Requested-With")
def detail(request, member, pk):
    edit_team = request.GET.get("team") == "1"
    if edit_team and request.headers.get("X-Requested-With") == "XMLHttpRequest":
        project = get_object_or_404(published_projects(), pk=pk, owner__member=member)
        return render(request, "projects/team_form.html", {"project": project, "team_form": TeamMemberForm(project)})
    credits = Contribution.objects.filter(
        profile__member__is_active=True, profile__member__user__is_active=True,
    ).select_related("profile")
    projects = project_cards(member).select_related("detail_image").defer("detail_image__image")
    project = get_object_or_404(projects.prefetch_related(Prefetch("contributions", queryset=credits)), pk=pk)
    own = project.owner.member_id == member.pk
    result_repository = repository_url(project.result_url)
    github_url = next((url for url in (project.repository, result_repository) if url.startswith("https://github.com/")), "")
    public_portfolio = (settings.DEMO_MODE and project.title in (COURSE, ARCHIVE)
                        and project.owner.member.user.username == GRADUATE)
    return render(request, "projects/detail.html", {
        "public_portfolio": public_portfolio, "archived_portfolio": public_portfolio and project.title == ARCHIVE,
        "project": project, "own": own, "member": member, "team_form": TeamMemberForm(project) if own and edit_team else None,
        "github_url": github_url,
        "show_repository_link": bool(project.repository_url and project.repository_url != project.result_url
                                     and (not github_url or project.repository != github_url)),
        "show_result_link": bool(project.result_url and (not github_url or result_repository != github_url)),
        "detail_image_url": reverse("projects:detail_image", args=[project.pk, project.detail_image.digest])
        if hasattr(project, "detail_image") else "",
    })


@member_only
@require_POST
def add_member(request, member, pk):
    with transaction.atomic():
        project = get_object_or_404(published_projects().select_for_update(of=("self",)), pk=pk, owner__member=member)
        form = TeamMemberForm(project, request.POST)
        if form.is_valid():
            _, created = Contribution.objects.get_or_create(project=project, profile=form.cleaned_data["profile"],
                                                            defaults={"role": form.cleaned_data["role"], "text": ""})
            messages.success(request, "Участник добавлен в команду." if created else "Участник уже в команде.")
        else:
            messages.error(request, "Выберите участника клуба и укажите роль длиной до 100 символов.")
    return redirect("projects:detail", pk=pk)


@member_only
@require_GET
def telegram_draft(request, member, opening_id):
    opening = get_object_or_404(TeamOpening.objects.select_related("project__owner__member"),
                                pk=opening_id, project__in=published_projects())
    project = opening.project
    if opening.closed:
        messages.info(request, "Набор на эту роль завершён.")
    elif project.owner.member_id == member.pk or project.contributions.filter(profile__member=member).exists():
        messages.info(request, "Вы уже в команде этого проекта.")
    elif not project.owner.telegram_url:
        messages.info(request, "Автор пока не открыл Telegram для связи.")
    else:
        profile = Profile.objects.filter(member=member).first()
        if not profile:
            messages.info(request, "Заполните профиль, чтобы добавить ссылку на него в сообщение.")
            return redirect(reverse("edit_profile") + "?" + urlencode({"telegram_role": opening.pk}))
        profile_path = reverse("person", args=[profile.pk])
        profile_url = settings.CLUB_PUBLIC_URL + profile_path if settings.CLUB_PUBLIC_URL else request.build_absolute_uri(profile_path)
        matches = opening.skills.filter(profile=profile).order_by("name").values_list("name", flat=True)
        skills = ", ".join(matches)
        offer = f"Могу взять задачи, где пригодятся {skills}." if skills else "Давай обсудим, что я могу сделать для команды?"
        draft = (f"Привет! Хочу поучаствовать в проекте «{project.title}». Меня интересует роль «{opening.role}».\n"
                 f"{offer}\nВот мой профиль в MAIKoresha — {profile_url}")
        return redirect(project.owner.telegram_url + "?" + urlencode({"text": draft}))
    return redirect("projects:detail", pk=project.pk)
