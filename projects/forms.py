from django import forms
from django.forms import formset_factory, inlineformset_factory

from club.models import Contribution, Profile, Project
from .models import TeamOpening


class MemberChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} · {obj.study_group}" if obj.study_group else obj.name


class TeamMemberForm(forms.Form):
    profile = MemberChoice(label="Участник", queryset=Profile.objects.none())
    role = forms.CharField(label="Роль в команде", max_length=100, required=False)

    def __init__(self, project, *args):
        super().__init__(*args)
        self.fields["profile"].queryset = Profile.objects.filter(
            member__is_active=True, member__user__is_active=True,
        ).exclude(pk=project.owner_id).only("pk", "name", "study_group")


class ProjectContributorForm(forms.Form):
    profile = MemberChoice(label="Участник", queryset=Profile.objects.none())
    role = forms.CharField(label="Роль", max_length=100, required=False)
    text = forms.CharField(label="Что сделал участник", max_length=Contribution._meta.get_field("text").max_length,
                           widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["profile"].queryset = Profile.objects.filter(
            member__is_active=True, member__user__is_active=True,
        ).exclude(pk=owner.pk).only("pk", "name", "study_group").order_by("name", "pk")


class ProjectContributorForms(forms.BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        profiles = set()
        for form in self.forms:
            data = form.cleaned_data
            if not data or data.get("DELETE"):
                continue
            profile = data["profile"]
            if profile.pk in profiles:
                form.add_error("profile", "Этот участник уже добавлен.")
            profiles.add(profile.pk)


ProjectContributorFormSet = formset_factory(ProjectContributorForm, formset=ProjectContributorForms,
                                            can_delete=True, max_num=30, validate_max=True, absolute_max=60)


class OpeningForm(forms.ModelForm):
    class Meta:
        model = TeamOpening
        fields = ["role", "skills", "closed"]
        widgets = {"role": forms.TextInput(attrs={"placeholder": "Например, фронтенд-разработчик"}),
                   "skills": forms.CheckboxSelectMultiple()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["skills"].queryset = self.fields["skills"].queryset.order_by("category", "name")


OpeningFormSet = inlineformset_factory(Project, TeamOpening, form=OpeningForm, extra=1, can_delete=False)
ProjectOpeningFormSet = inlineformset_factory(Project, TeamOpening, form=OpeningForm, extra=1, can_delete=True,
                                             max_num=30, validate_max=True, absolute_max=60)
