from django.conf import settings
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseNotAllowed
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from .models import Contribution, LinkedAccount, Membership, PilotInvitation, Profile, Project, Skill, SkillSuggestion, VerifiedEmail
from .recruiting import skill_key
from .forms import ProfileForm
from .models import GroupDirectoryEntry, RegistrationInvitation


admin.site.site_header = "MAIKoresha · Управление клубом"
admin.site.site_title = "Администрирование клуба"
admin.site.index_title = "Панель администратора"


@admin.register(PilotInvitation)
class InvitationAdmin(admin.ModelAdmin):
    search_fields = ["email"]


@admin.register(RegistrationInvitation)
class RegistrationInvitationAdmin(admin.ModelAdmin):
    list_display = ["__str__", "created_by", "created_at", "expires_at", "status", "used_by"]
    list_select_related = ["created_by", "used_by__user"]
    fields = ["created_by", "created_at", "expires_at", "status", "used_by", "used_at", "revoked_at"]
    readonly_fields = fields
    actions = ["revoke"]

    def has_manage_permission(self, request):
        return request.user.has_perm("club.manage_registration_invitation")

    def has_add_permission(self, request):
        return self.has_manage_permission(request)

    def has_view_permission(self, request, obj=None):
        return self.has_manage_permission(request) or super().has_view_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Статус")
    def status(self, invitation):
        if invitation.used_at:
            return "Использовано"
        if invitation.revoked_at:
            return "Отозвано"
        return "Действует" if invitation.active else "Просрочено"

    def add_view(self, request, form_url="", extra_context=None):
        if not self.has_manage_permission(request):
            raise PermissionDenied
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        context = {**self.admin_site.each_context(request), "title": "Создать ссылку", "opts": self.opts}
        if request.method == "POST":
            with transaction.atomic():
                invitation, token = RegistrationInvitation.create_link(request.user)
                self.log_addition(request, invitation, "Создана ссылка")
            path = reverse("invitation_open")
            base_url = settings.CLUB_PUBLIC_URL + path if settings.CLUB_PUBLIC_URL else request.build_absolute_uri(path)
            context.update(title="Ссылка создана", link=f"{base_url}#{token}", expires_at=invitation.expires_at)
        return TemplateResponse(request, "admin/club/registrationinvitation/create.html", context)

    @admin.action(permissions=["manage"], description="Отозвать действующие приглашения")
    @transaction.atomic
    def revoke(self, request, queryset):
        if not self.has_manage_permission(request):
            raise PermissionDenied
        count = 0
        for invitation in queryset.select_for_update(of=("self",)).order_by("pk"):
            if invitation.active:
                invitation.revoked_at = timezone.now()
                invitation.save(update_fields=["revoked_at"])
                self.log_change(request, invitation, "Приглашение отозвано")
                count += 1
        self.message_user(request, f"Отозвано приглашений: {count}.")


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    fields = ["user", "is_active", "registration_step", "requested_group"]
    list_display = ["user", "is_active"]
    list_filter = ["is_active", "registration_step", ("requested_group", admin.EmptyFieldListFilter)]
    search_fields = ["user__username", "emails__address", "profile__name", "requested_group"]
    readonly_fields = ["user", "registration_step", "requested_group"]

    def has_add_permission(self, request):
        return False


@admin.register(GroupDirectoryEntry)
class GroupDirectoryAdmin(admin.ModelAdmin):
    list_display = ["code", "course", "source"]
    list_filter = ["course"]
    search_fields = ["code"]


class IdentityAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(VerifiedEmail)
class EmailAdmin(IdentityAdmin):
    list_display = ["address", "member", "kind"]
    list_filter = ["kind"]
    search_fields = ["address"]


@admin.register(LinkedAccount)
class LinkedAccountAdmin(IdentityAdmin):
    list_display = ["provider", "username", "member"]
    list_filter = ["provider"]
    search_fields = ["username", "member__profile__name"]


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    form = ProfileForm
    exclude = ["seeks_internship", "seeks_job", "seeks_project"]
    list_display = ["name", "study_group", "is_graduate", "graduation_year", "member"]
    list_filter = ["is_graduate", "graduation_year"]
    search_fields = ["name", "study_group"]
    filter_horizontal = ["skills"]
    readonly_fields = ["member"]

    def has_add_permission(self, request):
        return False


class ContributionInline(admin.TabularInline):
    model = Contribution
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ["title", "owner"]
    search_fields = ["title", "owner__name"]
    inlines = [ContributionInline]


admin.site.register(Skill)


@admin.register(SkillSuggestion)
class SuggestionAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "member", "status"]
    list_filter = ["status", "category"]
    readonly_fields = ["name", "category", "reason", "member", "status"]
    exclude = ["key"]
    actions = ["approve", "reject"]

    def has_add_permission(self, request):
        return False

    def has_publish_permission(self, request):
        return self.has_change_permission(request) and request.user.has_perm("club.add_skill")

    @admin.action(description="Одобрить и добавить в справочник", permissions=["publish"])
    @transaction.atomic
    def approve(self, request, queryset):
        existing = {skill_key(name) for name in Skill.objects.values_list("name", flat=True)}
        for item in queryset.select_for_update().filter(status="pending"):
            if item.key not in existing:
                slug = slugify(item.name)[:35]
                if not slug or Skill.objects.filter(slug=slug).exists():
                    slug = f"proposal-{item.pk}"
                    while Skill.objects.filter(slug=slug).exists():
                        slug = "s" + slug
                Skill.objects.create(slug=slug, name=item.name, category=item.category)
                existing.add(item.key)
            item.status = "approved"
            item.save(update_fields=["status"])

    @admin.action(description="Отклонить предложения", permissions=["change"])
    def reject(self, request, queryset):
        queryset.filter(status="pending").update(status="rejected")
