from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from club.forms import ProjectCreationForm, ProjectForm
from club.models import Contribution, Profile, Project
from club.thumbnails import digest
from club.access import member_only
from .covers import request_repository_cover
from .forms import OpeningFormSet, ProjectContributorFormSet, ProjectOpeningFormSet
from .models import ProjectCover, ProjectDetailImage, ProjectSpotlight
from .recruitment import member_projects


def save_images(project, data):
    for model, upload_field, remove_field in (
        (ProjectCover, "cover_file", "remove_cover"),
        (ProjectDetailImage, "detail_file", "remove_detail_image"),
        (ProjectSpotlight, "spotlight_file", "remove_spotlight"),
    ):
        image = data[upload_field]
        if image:
            model.objects.update_or_create(project=project, defaults={"image": image, "digest": digest(image)})
        elif data.get(remove_field):
            model.objects.filter(project=project).delete()


@transaction.atomic
def save_project(form, profile, openings, contributors, previous_repository):
    project = form.save(commit=False)
    data = form.cleaned_data
    credit = {"text": data["contribution"]}
    is_owner = project.pk is None or project.owner_id == profile.pk
    if project.pk is None:
        # A retry returns the entire committed team and roles. Older forms have no ID.
        if submission_id := data.get("submission_id"):
            get_object_or_404(Profile.objects.select_for_update(of=("self",)), pk=profile.pk,
                              member__is_active=True, member__user__is_active=True)
            existing = Project.objects.filter(owner=profile, submission_id=submission_id).first()
            if existing is not None:
                return existing
            project.submission_id = submission_id
        project.owner = profile
        project.save()
        credit["role"] = data["owner_role"]
        if contributors.is_bound:
            Contribution.objects.bulk_create([
                Contribution(project=project, profile=row["profile"], role=row["role"], text=row["text"])
                for row in contributors.cleaned_data if row and not row.get("DELETE")
            ])
    else:
        # Recheck access at write time. Revoked membership must never recreate a credit.
        allowed = member_projects(profile.member).select_for_update(of=("self",)).values("pk")
        if is_owner:
            allowed = allowed.filter(owner=profile)
        get_object_or_404(allowed, pk=project.pk)
        project.save(update_fields=["title", "description", "result_url", "repository_url"])
    if is_owner:
        Contribution.objects.update_or_create(project=project, profile=profile, defaults=credit)
    elif not Contribution.objects.filter(project=project, profile=profile).update(**credit):
        raise Http404
    save_images(project, data)
    if "technologies" in form.data or "technologies_present" in form.data:
        project.technologies.set(data["technologies"])
    if openings is not None and openings.is_bound:
        openings.instance = project
        openings.save()

    project.__dict__.pop("repository", None)
    if project.repository and not data["cover_file"] and (
        data.get("remove_cover") or (project.repository != previous_repository and not hasattr(project, "cover"))
    ):
        request_repository_cover(project.repository)
    return project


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
    post = request.POST if request.method == "POST" else None
    project = None
    initial = {}
    if pk is not None:
        editable = member_projects(member).select_related("detail_image", "spotlight").defer("detail_image__image", "spotlight__image")
        project = get_object_or_404(editable, pk=pk)
        initial["contribution"] = project.contributions.filter(profile=profile).values_list("text", flat=True).first() or ""
    previous_repository = project.repository if project else ""
    form_class = ProjectForm if project else ProjectCreationForm
    form = form_class(post, request.FILES or None, instance=project, initial=initial)
    openings = contributors = None
    has_openings = post is not None and any(key.startswith("openings-") for key in post)
    if not project or project.owner_id == profile.pk:
        formset = OpeningFormSet if project else ProjectOpeningFormSet
        openings = formset(post if has_openings else None, instance=form.instance, prefix="openings")
    elif has_openings:
        return HttpResponseForbidden()
    if not project:
        has_team = post is not None and any(key.startswith("contributors-") for key in post)
        contributors = ProjectContributorFormSet(post if has_team else None, prefix="contributors", form_kwargs={"owner": profile})
    if post is not None and all(f.is_valid() for f in (form, openings, contributors) if f is not None and f.is_bound):
        project = save_project(form, profile, openings, contributors, previous_repository)
        return redirect("projects:detail", pk=project.pk) if in_projects else redirect("person", pk=profile.pk)
    cancel_url = reverse("person", args=[profile.pk])
    if in_projects:
        cancel_url = reverse("projects:detail", args=[pk]) if pk else reverse("projects:index")
    return render(request, "edit.html" if project else "projects/create.html", {
        "form": form, "title": "Редактировать проект" if project else "Добавить проект",
        "intro": "Опишите проект, свой вклад и открытые роли в команде." if openings is not None else "Обновите карточку проекта и свой вклад.",
        "cancel_url": cancel_url, "openings": openings, "contributors": contributors, "owner": profile,
    })
