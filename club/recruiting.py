import unicodedata
from contextlib import nullcontext

from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Min, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.templatetags.static import static
from django.views.decorators.http import require_http_methods

from .companies import directory, normalized
from .forms import JobForm
from .models import Profile, Skill, SkillSuggestion, WorkExperience
from .search import public_jobs, published_profiles, search_context
from .access import member_only


def skill_key(name):
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


@member_only
def map_results(request, member):
    return render(request, "map_results.html", search_context(request.GET, member=member, include_choices=False))


@member_only
@require_http_methods(["GET"])
def company_suggestions(request, member):
    query = request.GET.get("q", "").strip()[:150]
    catalog = directory()
    key = catalog.key(query)
    options = [
        {"name": entry["name"], "logo": static(entry["logo"]) if entry.get("logo") else ""}
        for entry in (catalog.by_id[company] for company in catalog.matching(query))
    ]
    manual = public_jobs().filter(profile__in=published_profiles().values("pk"), company_key__startswith="manual:").filter(
        Q(organization__casefold__contains=query.casefold()) | Q(company_key=key))
    names = manual.values("company_key").annotate(name=Min("organization")).order_by("name").values_list("name", flat=True)
    options.extend({"name": name, "logo": ""} for name in names[:15])
    options.sort(key=lambda option: (catalog.key(option["name"]) != key, normalized(option["name"])))
    return JsonResponse({"companies": options[:15]})


def ensure_primary(profile):
    first = profile.jobs.filter(is_current=True, is_visible=True).first()
    if first and not first.is_primary:
        profile.jobs.filter(pk=first.pk).update(is_primary=True)


@member_only
@require_http_methods(["GET", "POST"])
def edit_job(request, member, pk=None):
    profile = Profile.objects.filter(member=member).first()
    if not profile:
        messages.info(request, "Сначала заполните профиль, затем откроется форма опыта работы.")
        return redirect(reverse("edit_profile") + "?section=experience")
    in_settings = request.GET.get("section") == "settings"
    return_url = (reverse("edit_profile", query={"section": "settings"}, fragment="experience")
                  if in_settings else reverse("person", args=[profile.pk]))
    jobs = profile.jobs
    data = request.POST.copy() if request.method == "POST" else None
    inline = in_settings and pk is None and data is not None and request.headers.get("X-Requested-With") == "XMLHttpRequest"
    with transaction.atomic() if data is not None else nullcontext():
        if data is not None:
            # Serialize changes to the chosen workplace, including deletion and replacement.
            Profile.objects.select_for_update().get(pk=profile.pk)
        job = get_object_or_404(jobs, pk=pk) if pk else WorkExperience(profile=profile)
        if data is not None and "work_flags" not in data:
            # Forms already open during rollout used an empty end month to mean current.
            if not data.get("end"):
                data.setdefault("is_current", "on")
            for flag in ("is_visible", "is_primary", "can_refer", "can_tell"):
                if getattr(job, flag):
                    data.setdefault(flag, "on")
        form = JobForm(data, instance=job)
        deleting = pk and data is not None and data.get("action") == "delete"
        if data is not None and (deleting or form.is_valid()):
            if deleting:
                job.delete()
            else:
                if form.cleaned_data["is_primary"]:
                    jobs.filter(is_primary=True).exclude(pk=pk).update(is_primary=False)
                form.save()
            ensure_primary(profile)
            if not inline:
                return redirect(return_url)
            workplaces = list(jobs.all())
    if inline:
        if form.errors:
            return JsonResponse({"html": render_to_string("job_fields.html", {"form": form})}, status=422)
        return JsonResponse({"html": render_to_string("workplaces.html", {"jobs": workplaces, "manage": True})})
    return render(request, "edit.html", {
        "job_editor": True, "form": form, "title": "Редактировать место работы" if pk else "Добавить место работы",
        "intro": "Для добавления достаточно компании и должности.",
        "cancel_url": return_url, "deletable": bool(pk),
        "account_tab": "profile" if in_settings else None, "profile": profile,
    })


class SuggestForm(forms.Form):
    name = forms.CharField(label="Название навыка", max_length=48)
    category = forms.ChoiceField(label="Направление")
    reason = forms.CharField(label="Где применяется", max_length=240, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        categories = set(Skill.objects.values_list("category", flat=True)) | {"Другие навыки"}
        self.fields["category"].choices = [(name, name) for name in sorted(categories)]


@member_only
@require_http_methods(["GET", "POST"])
def suggest_skill(request, member):
    form = SuggestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        key = skill_key(data["name"])
        with transaction.atomic():
            if any(skill_key(name) == key for name in Skill.objects.values_list("name", flat=True)):
                form.add_error("name", "Такой навык уже есть в справочнике.")
            else:
                _, created = SkillSuggestion.objects.get_or_create(key=key, defaults={**data, "member": member})
                if created:
                    messages.success(request, "Предложение отправлено администратору.")
                    return redirect("suggest_skill")
                form.add_error("name", "Такой навык уже предлагали.")
    return render(request, "suggest.html", {"form": form, "suggestions": SkillSuggestion.objects.filter(member=member).order_by("-pk")})
