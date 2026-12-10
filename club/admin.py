from django.contrib import admin
from django.db import transaction
from django.utils.text import slugify

from .models import Contribution, LinkedAccount, Membership, PilotInvitation, Profile, Project, Skill, SkillSuggestion, VerifiedEmail
from .recruiting import skill_key
from .forms import ProfileForm
from .models import GroupDirectoryEntry


admin.site.site_header = "MAIKoresha · Управление клубом"
admin.site.site_title = "Администрирование клуба"
admin.site.index_title = "Панель администратора"


@admin.register(PilotInvitation)
class InvitationAdmin(admin.ModelAdmin):
    search_fields = ["email"]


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
