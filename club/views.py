from functools import partial, wraps

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import json_script
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django.views.decorators.vary import vary_on_headers

from projects.covers import request_repository_cover
from projects.forms import OpeningFormSet, ProjectContributorFormSet, ProjectOpeningFormSet
from projects.models import ProjectCover, ProjectDetailImage, ProjectSpotlight, TeamOpening
from projects.recruitment import attach_project_cards, published_projects

from . import galaxies
from .demo_portfolio import GRADUATE, example_origin
from .forms import JobForm, ProfileCompletionForm, ProfileForm, ProjectCreationForm, ProjectForm
from .signin import profile_complete
from .imported_profile import aggregate_fields
from .map_connections import MAX_DISTANCE, PAGE_SIZE, connection_options, find_connections, path_page
from .models import Contribution, LinkedAccount, Membership, Profile, Project, UploadedAvatar
from .providers import configured
from .search import people_params, published_profiles, search_context, with_careers, work_conditions
from .thumbnails import digest, image_errors_uncached


def member_only(view=None, *, image=False):
    if view is None:
        return partial(member_only, image=image)
    @login_required
    @wraps(view)
    def guarded(request, *args, **kwargs):
        member = Membership.objects.filter(user=request.user, is_active=True).first()
        if member is None:
            return render(request, "entrance.html", {"denied": True}, status=403)
        request.club_member = member
        return view(request, member, *args, **kwargs)
    return image_errors_uncached(guarded) if image else never_cache(guarded)


def people_view_context(request, member, view, open_search=False, *, include_matches=True):
    fragment = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    context = search_context(request.GET, include_matches=include_matches, member=member,
                             include_choices=not fragment, include_credits=view == "directory")
    filters = people_params(request.GET)
    filters.pop("search", None)
    filters.pop("page", None)
    filters.pop("batch", None)
    options = connection_options(request.GET)
    selected_person = published_profiles().filter(pk=options["person"]).values("id", "name").first() if options["person"] else None
    opened = filters.copy()
    opened["search"] = "1"
    search_open = request.GET.get("search") != "0" and (open_search or context["filtered"] or "search" in request.GET)
    if context["filtered"]:
        filters["search"] = "0"
    context.update(
        member=member, people_view=view, people_path=reverse(view), search_open=search_open,
        open_search_url=reverse(view, query=opened), close_search_url=reverse(view, query=filters),
        people_query=(opened if search_open else filters).urlencode(),
        connection_options=options, connection_person=selected_person,
        demo_path_origin=example_origin(request.GET),
    )
    return context


@member_only
@require_http_methods(["GET"])
def initial_sky(request, member):
    if not profile_complete(member):
        return redirect("complete_profile")
    return JsonResponse(galaxies.first_sky(member), encoder=galaxies.MapJSONEncoder)


@member_only
@require_http_methods(["GET", "POST"])
def complete_profile(request, member):
    if profile_complete(member):
        return redirect("home")
    profile = Profile.objects.filter(member=member).first()
    form = ProfileCompletionForm(request.POST if request.method == "POST" else None, instance=profile, member=member)
    if request.method == "POST" and form.is_valid():
        Profile.objects.update_or_create(member=member, defaults={
            "name": form.cleaned_data["name"], "study_group": form.cleaned_data["study_group"],
        })
        return redirect("home")
    return render(request, "complete_profile.html", {"form": form, "member": member})


@member_only
@vary_on_headers("X-Requested-With")
def home(request, member):
    if not profile_complete(member):
        return redirect("complete_profile")
    fragment = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    context = people_view_context(request, member, "home", include_matches=fragment)
    if fragment:
        context["people"] = [galaxies.star(row["person"], member) for row in context["matches"]] if context["filtered"] else []
        context["matches_script"] = json_script(context["people"], "map-matches", encoder=galaxies.MapJSONEncoder)
        return render(request, "star_results.html", context)
    if request.session.pop("welcome_member", None) == member.pk:
        linked = set(member.linked_accounts.values_list("provider", flat=True))
        context["welcome"] = True
        context["welcome_services"] = [label for key, label in LinkedAccount.Provider.choices if key not in linked]
    sky = galaxies.first_sky(member)
    context.update(sky=sky, sky_script=json_script(sky, "galaxy-map", encoder=galaxies.MapJSONEncoder),
                   has_profile=any(p["self"] for p in sky["people"]), defer_catalog=True)
    return render(request, "star_map.html", context)


@member_only
def star_page(request, member):
    after = request.GET.get("after", "0")
    if not after.isascii() or not after.isdecimal() or len(after) > 18:
        return HttpResponseBadRequest()
    if "project" in request.GET:
        project = get_object_or_404(published_projects(), pk=positive_id(request.GET["project"]))
        query = galaxies.team([project])
    elif "region" in request.GET:
        query = galaxies.cohort_profiles(request.GET["region"])
    else:
        return HttpResponseBadRequest()
    return JsonResponse(galaxies.page(query, member, int(after)), encoder=galaxies.MapJSONEncoder)


def positive_id(value):
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 18 else 0


@member_only
def map_connections(request, member):
    kind = request.GET.get("type", "all")
    mode = request.GET.get("mode", "from")
    distance = positive_id(request.GET.get("distance", "1"))
    after = request.GET.get("after", "0")
    if (kind not in {"all", "projects", "groups"} or mode not in {"from", "via", "to"}
            or not 1 <= distance <= MAX_DISTANCE or not after.isascii() or not after.isdecimal() or len(after) > 9):
        return HttpResponseBadRequest()
    origin = example_origin(request.GET) or published_profiles().filter(member=member).values_list("pk", flat=True).first()
    if origin is None:
        return JsonResponse({"needs_profile": True})
    person = None
    if mode in {"via", "to"}:
        person = positive_id(request.GET.get("person", ""))
        if not published_profiles().filter(pk=person).exists():
            return JsonResponse({}, status=404)
    routes, reason, prefix = find_connections(origin, kind, distance, mode, person)
    families = routes.families
    basic = search_context(request.GET, include_matches=False, apply_lens=False, include_choices=False)
    if basic["filtered"]:
        matching = set(basic["people_queryset"].filter(pk__in=[path[-1] for _, _, path in routes]).values_list("pk", flat=True))
        routes = [route for route in routes if route[2][-1] in matching]
    offset = int(after)
    if "variant_target" in request.GET:
        from itertools import islice
        target = positive_id(request.GET["variant_target"])
        if target not in {route[2][-1] for route in routes}:
            return JsonResponse({}, status=404)
        family = families[target]
        variants = list(islice(family.variants(), offset, offset + PAGE_SIZE + 1))
        return JsonResponse({**path_page(variants[:PAGE_SIZE], member, kind), "path_count": str(family.graph[2]),
                             "after": offset + PAGE_SIZE if len(variants) > PAGE_SIZE else None},
                            encoder=galaxies.MapJSONEncoder)
    page_routes = routes[offset:offset + PAGE_SIZE]
    result = path_page(([prefix] if prefix else []) + page_routes, member, kind, families)
    result["prefix"] = next((route for route in result["routes"] if mode == "via" and route["target"] == person), None)
    if result["prefix"]:
        result["routes"].remove(result["prefix"])
    return JsonResponse({**result, "reason": reason, "total": len(routes),
                         "after": offset + PAGE_SIZE if offset + PAGE_SIZE < len(routes) else None},
                        encoder=galaxies.MapJSONEncoder)


@member_only
def connection_people(request, member):
    from .search import filter_words
    people = filter_words(published_profiles(), request.GET.get("q", "").strip()[:100].casefold().split())
    return JsonResponse({"people": list(people.values("id", "name", "study_group")[:20])})


@member_only
def map_projects(request, member):
    return JsonResponse({"projects": list(galaxies.project_index())})


@member_only
def star_card(request, member, pk):
    people = published_profiles().select_related("member__user")
    profile = get_object_or_404(with_careers(people, work_conditions(request.GET)), pk=pk)
    projects = attach_project_cards([profile], member)
    job = profile.current_job
    return JsonResponse({
        "is_staff": profile.member.user.is_staff,
        "projects": [{"id": project.pk, "title": project.title} for project in projects],
        "html": render_to_string("star_projects.html", {"projects": profile.preview_projects}, request=request),
        "career": render_to_string("career_summary.html", {"profile": profile, "show_help": True}),
        "logo": static(job.company["logo"]) if job and job.company.get("logo") else "",
        **galaxies.relationships(Profile.objects.filter(member=member).first(), profile),
    })


@member_only
@vary_on_headers("X-Requested-With")
def directory(request, member, open_search=False):
    if not profile_complete(member):
        return redirect("complete_profile")
    context = people_view_context(request, member, "directory", open_search=open_search)
    attach_project_cards((row["person"] for row in context["matches"]), member)
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return render(request, "directory_results.html", context)
    return render(request, "directory.html", context)


@member_only
def person(request, member, pk):
    people = with_careers(published_profiles().select_related("member__user"))
    if settings.DEMO_MODE:
        people = people.annotate(demo_username=F("member__user__username"))
    profile = get_object_or_404(people, pk=pk)
    credits = {credit.project_id: credit for credit in profile.contributions.all()}
    projects = published_projects().filter(Q(owner=profile) | Q(pk__in=credits)).annotate(
        recruiting=Exists(TeamOpening.objects.filter(project_id=OuterRef("pk"), closed=False))
    ).order_by("-recruiting", "-pk").values("pk", "title", "description", "result_url", "recruiting", "owner_id")
    works = [(project, credits.get(project["pk"])) for project in projects]
    demo_profile = settings.DEMO_MODE and profile.demo_username.startswith("demo-")
    return render(request, "person.html", {"profile": profile, "works": works, "demo_profile": demo_profile,
                                          "graduate_portfolio": demo_profile and profile.demo_username == GRADUATE})


@member_only
@require_http_methods(["GET", "POST"])
def edit_profile(request, member):
    profile = Profile.objects.filter(member=member).first()
    form = ProfileForm(request.POST if request.method == "POST" else None, instance=profile,
                       member=member, import_source=request.GET.get("source"))
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            fields = ("name", "study_group", "graduation_year", "map_photo", "desired_role", "github_url", "telegram_username")
            defaults = {field: form.cleaned_data[field] for field in fields if field in form.cleaned_data}
            if "seeking_present" in request.POST or "seeking" in request.POST or "opportunity" in request.POST:
                defaults.update(form.seeking_updates())
            saved, _ = Profile.objects.update_or_create(
                member=member, defaults=defaults,
            )
            saved.skills.set(form.cleaned_data["skills"])
        if request.GET.get("section") == "experience":
            return redirect("add_job")
        if request.GET.get("section") == "projects":
            return redirect("projects:new")
        if request.GET.get("section") == "settings":
            messages.success(request, "Профиль сохранён.")
            return redirect(reverse("edit_profile", query={"section": "settings"}))
        role_id = request.GET.get("telegram_role", "")
        if role_id.isascii() and role_id.isdecimal() and len(role_id) <= 18:
            return redirect("projects:telegram_draft", opening_id=role_id)
        if profile is None:
            return redirect("add_project")
        return redirect("person", pk=saved.pk)
    connection_messages = {"service-" + key: [] for key in LinkedAccount.Provider.values}
    page_messages = []
    for message in messages.get_messages(request):
        connection_messages.get(message.extra_tags, page_messages).append(message)
    connections = []
    for key, label in LinkedAccount.Provider.choices:
        field_name = form.link_fields[key]
        connections.append({
            "key": key, "label": label, "ready": configured(key), "account": form.linked_accounts.get(key),
            "messages": connection_messages["service-" + key],
            "connect": key + "_connect", "disconnect": key + "_disconnect", "visibility": key + "_visibility",
            "visible": getattr(member, "show_" + key), "manual_field": form[field_name] if field_name in form.fields else None,
        })
    return render(request, "edit.html", {
        "form": form, "title": "Настройки профиля", "profile": profile, "connections": connections, "account_tab": "profile",
        "add_workplace": JobForm() if profile else None,
        "messages": page_messages,
        "editor_fields": [field for field in form if field.name not in form.link_fields.values()],
        "imported_fields": aggregate_fields(form.linked_accounts.values()),
        "avatar_member": member, "has_uploaded_avatar": UploadedAvatar.objects.filter(member=member).exists(),
        "intro": "По этим данным участники клуба смогут найти вас в каталоге.",
        "cancel_url": reverse("account_settings"),
    })


@member_only
@require_http_methods(["GET", "POST"])
def edit_project(request, member, pk=None):
    in_projects = request.resolver_match.namespace == "projects"
    profile = Profile.objects.filter(member=member).first()
    if not profile:
        if in_projects:
            messages.info(request, "Добавьте имя и группу, чтобы опубликовать проект.")
            return redirect(reverse("edit_profile") + "?section=projects")
        return redirect("edit_profile")
    project = get_object_or_404(Project, pk=pk, owner=profile) if pk else None
    previous_repository = project.repository if project else ""
    initial = {}
    if project:
        initial["contribution"] = project.contributions.filter(profile=profile).values_list("text", flat=True).first() or ""
    posting = request.method == "POST"
    form_class = ProjectForm if project else ProjectCreationForm
    form = form_class(request.POST if posting else None, request.FILES or None, instance=project, initial=initial)
    # Older clients can still save the project without changing its recruitment.
    roles_submitted = posting and any(name.startswith("openings-") for name in request.POST)
    opening_class = OpeningFormSet if project else ProjectOpeningFormSet
    openings = opening_class(request.POST if roles_submitted else None, instance=form.instance, prefix="openings")
    contributors = None
    if not project:
        contributors_submitted = posting and any(name.startswith("contributors-") for name in request.POST)
        contributors = ProjectContributorFormSet(request.POST if contributors_submitted else None, prefix="contributors",
                                                form_kwargs={"owner": profile})
    if posting and all((form.is_valid(), not roles_submitted or openings.is_valid(),
                        contributors is None or not contributors.is_bound or contributors.is_valid())):
        with transaction.atomic():
            saved = form.save(commit=False)
            saved.owner = profile
            saved.save()
            image = form.cleaned_data["cover_file"]
            if image:
                ProjectCover.objects.update_or_create(project=saved, defaults={"image": image, "digest": digest(image)})
            elif form.cleaned_data.get("remove_cover"):
                ProjectCover.objects.filter(project=saved).delete()
            for model, upload_field, remove_field in (
                (ProjectDetailImage, "detail_file", "remove_detail_image"),
                (ProjectSpotlight, "spotlight_file", "remove_spotlight"),
            ):
                upload = form.cleaned_data[upload_field]
                if upload:
                    model.objects.update_or_create(project=saved, defaults={"image": upload, "digest": digest(upload)})
                elif form.cleaned_data.get(remove_field):
                    model.objects.filter(project=saved).delete()
            if "technologies" in request.POST or "technologies_present" in request.POST:
                saved.technologies.set(form.cleaned_data["technologies"])
            if roles_submitted:
                openings.instance = saved
                openings.save()
            own_credit = {"text": form.cleaned_data["contribution"]}
            if contributors is not None:
                own_credit["role"] = form.cleaned_data["owner_role"]
                if contributors.is_bound:
                    Contribution.objects.bulk_create([
                        Contribution(project=saved, profile=data["profile"], role=data["role"], text=data["text"])
                        for data in contributors.cleaned_data if data and not data.get("DELETE")
                    ])
            Contribution.objects.update_or_create(project=saved, profile=profile, defaults=own_credit)
            # ModelForm mutates its instance, so recompute the repository after saving.
            saved.__dict__.pop("repository", None)
            removed_cover = form.cleaned_data.get("remove_cover")
            if (saved.repository and not image and (saved.repository != previous_repository or removed_cover)
                    and (removed_cover or not hasattr(saved, "cover"))):
                request_repository_cover(saved.repository)
        if in_projects:
            return redirect("projects:detail", pk=saved.pk)
        return redirect("person", pk=profile.pk)
    cancel_url = reverse("person", args=[profile.pk])
    if in_projects:
        cancel_url = reverse("projects:detail", args=[pk]) if pk else reverse("projects:index")
    return render(request, "edit.html" if project else "projects/create.html", {
        "form": form, "title": "Редактировать проект" if project else "Добавить проект",
        "intro": "Опишите проект, свой вклад и открытые роли в команде.",
        "cancel_url": cancel_url, "openings": openings, "contributors": contributors, "owner": profile,
    })
