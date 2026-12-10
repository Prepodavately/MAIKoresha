import re
from urllib.parse import urlsplit
from uuid import uuid4

from django import forms
from django.utils import timezone

from .models import Contribution, Profile, Project, Skill, WorkExperience
from .groups import parse_group
from .thumbnails import MAX_BYTES, webp
from projects.covers import repository_url


class JobForm(forms.ModelForm):
    class Meta:
        model = WorkExperience
        fields = ["organization", "role", "is_current", "is_primary", "can_tell", "can_refer",
                  "is_visible", "start", "end", "description"]
        labels = {"organization": "Компания", "role": "Должность"}
        widgets = {
            "start": forms.DateInput(format="%Y-%m", attrs={"type": "month"}),
            "end": forms.DateInput(format="%Y-%m", attrs={"type": "month"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ("start", "end"):
            self.fields[field].input_formats = ["%Y-%m"]
        self.fields["organization"].widget.attrs.update({"autocomplete": "off", "data-company-input": ""})

    def clean(self):
        data = super().clean()
        if data.get("is_current"):
            data["end"] = None
        else:
            data["can_refer"] = False
        if not (data.get("is_current") and data.get("is_visible")):
            data["is_primary"] = False
        start, end = data.get("start"), data.get("end")
        today = timezone.localdate()
        if start and start > today:
            self.add_error("start", "Начало работы не может быть в будущем.")
        if end and (end > today or (start and end < start)):
            self.add_error("end", "Укажите месяц от начала работы до текущего месяца.")
        return data


class ProfileForm(forms.ModelForm):
    link_fields = {"github": "github_url", "telegram": "telegram_username"}
    seeking = forms.MultipleChoiceField(label="Что ищу сейчас", choices=Profile.SEEKING, required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Можно выбрать несколько. Отмеченные статусы видны участникам клуба. «Ищу команду» — для участия в студенческом проекте.")

    def __init__(self, *args, member=None, import_source=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["seeking"] = [key for key, _ in Profile.SEEKING if getattr(self.instance, "seeks_" + key)]
        self.fields["study_group"].required = True
        self.fields["study_group"].error_messages["required"] = "Укажите группу МАИ."
        skills = self.fields["skills"]
        skills.required = False
        skills.queryset = skills.queryset.order_by("category", "name")
        if member is None:
            return
        self.fields.pop("is_graduate")
        if not self.instance.is_graduate:
            self.fields.pop("graduation_year")
        accounts = self.linked_accounts = {
            item.provider: item for item in member.linked_accounts.all() if item.provider in self.link_fields
        }
        for provider, field_name in self.link_fields.items():
            if provider in accounts:
                self.fields.pop(field_name, None)
            else:
                self.fields[field_name].widget.attrs["form"] = "editor-form"
        if self.is_bound:
            return
        # A new profile gets the available defaults. An existing profile imports only the chosen source.
        sources = [import_source] if import_source else []
        if import_source == "all" or (not self.instance.pk and not import_source):
            sources = ["telegram", "github"]
        for source in sources:
            account = accounts.get(source)
            if account and account.details.get("name"):
                self.initial["name"] = account.details["name"]
                break

    telegram_username = forms.CharField(
        label="Telegram", max_length=100, required=False,
        widget=forms.TextInput(attrs={"placeholder": "@username или https://t.me/username"}),
    )

    class Meta:
        model = Profile
        fields = ["name", "study_group", "is_graduate", "graduation_year", "map_photo",
                  "desired_role", "seeking", "skills", "github_url", "telegram_username"]
        help_texts = {"study_group": "Курс определяется по коду группы.",
                      "graduation_year": "Для выпускников. Можно оставить пустым."}
        labels = {"study_group": "Группа МАИ", "map_photo": "Показывать моё фото другим на карте при приближении"}
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name", "placeholder": "Имя и фамилия"}),
            "study_group": forms.TextInput(attrs={"placeholder": "М8О-103БВ-26", "spellcheck": "false"}),
            "skills": forms.CheckboxSelectMultiple(),
            "github_url": forms.URLInput(attrs={"placeholder": "https://github.com/username"}),
        }

    def clean_study_group(self):
        value = self.cleaned_data["study_group"]
        info = parse_group(value)
        if info:
            return info.code
        if self.instance.pk and value == self.instance.study_group:
            return value
        raise forms.ValidationError("Введите полное обозначение из личного кабинета МАИ, например М8О-103БВ-26.")

    def seeking_updates(self):
        if "opportunity" in self.data and "seeking_present" not in self.data and "seeking" not in self.data:
            selected = [self.data["opportunity"]]
        else:
            selected = self.cleaned_data["seeking"]
        return {"seeks_" + key: key in selected for key, _ in Profile.SEEKING}

    def save(self, commit=True):
        profile = super().save(commit=False)
        if "seeking" in self.fields:
            for field, selected in self.seeking_updates().items():
                setattr(profile, field, selected)
        if commit:
            profile.save()
            self.save_m2m()
        return profile

    def clean_github_url(self):
        value = self.cleaned_data["github_url"]
        if value:
            url = urlsplit(value)
            if url.scheme != "https" or url.netloc.lower() != "github.com" or not url.path.strip("/"):
                raise forms.ValidationError("Укажите HTTPS-ссылку на профиль GitHub.")
        return value

    def clean_telegram_username(self):
        value = self.cleaned_data["telegram_username"]
        if value.startswith("https://t.me/"):
            value = value.removeprefix("https://t.me/").removesuffix("/")
        else:
            value = value.removeprefix("@")
        if value and not re.fullmatch(r"[A-Za-z0-9_]{5,32}", value):
            raise forms.ValidationError("Введите имя Telegram из 5–32 латинских букв, цифр и подчёркиваний.")
        return value


class ProfileCompletionForm(ProfileForm):
    """The minimum public identity, using the same group validation as settings."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields = {key: self.fields[key] for key in ("name", "study_group")}


class ProjectForm(forms.ModelForm):
    cover_file = forms.FileField(label="Фото для карточки в каталоге · 1:1", required=False,
        help_text="До 5 МБ. Изображение обрезается по центру до квадрата.",
        widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp,image/gif"}))
    detail_file = forms.FileField(label="Фото внутри проекта · 2:1", required=False,
        help_text="До 5 МБ. Изображение обрезается по центру до формата 2:1.",
        widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp,image/gif"}))
    spotlight_file = forms.FileField(label="Фото для «В центре внимания» · 32:9", required=False,
        help_text="До 5 МБ. Изображение обрезается по центру до формата 32:9.",
        widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp,image/gif"}))
    remove_cover = forms.BooleanField(label="Убрать свою обложку и использовать превью репозитория", required=False)
    remove_detail_image = forms.BooleanField(label="Убрать отдельное фото внутри проекта", required=False)
    remove_spotlight = forms.BooleanField(label="Убрать фото для «В центре внимания»", required=False)
    contribution = forms.CharField(
        label="Мой вклад", max_length=Contribution._meta.get_field("text").max_length,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Какую часть работы сделали лично вы?"}),
    )

    class Meta:
        model = Project
        fields = ["title", "description", "technologies", "contribution", "result_url", "repository_url",
                  "cover_file", "remove_cover", "detail_file", "remove_detail_image", "spotlight_file", "remove_spotlight"]
        help_texts = {"repository_url": "GitHub или GitLab.com. Если в публичном репозитории есть обложка или скриншот, клуб сможет использовать их для карточки."}
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "Что делает проект и для кого?"}),
            "technologies": forms.CheckboxSelectMultiple(),
            "result_url": forms.URLInput(attrs={"placeholder": "https://…"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["technologies"].queryset = Skill.objects.order_by("category", "name")
        if not self.instance.pk or not hasattr(self.instance, "cover"):
            self.fields.pop("remove_cover")
        if not self.instance.pk or not hasattr(self.instance, "detail_image"):
            self.fields.pop("remove_detail_image")
        if not self.instance.pk or not hasattr(self.instance, "spotlight"):
            self.fields.pop("remove_spotlight")

    def clean_repository_url(self):
        value = self.cleaned_data["repository_url"]
        if self.is_bound and "repository_url" not in self.data:
            return self.instance.repository_url
        if value and not repository_url(value):
            raise forms.ValidationError("Укажите ссылку на репозиторий GitHub или GitLab.com.")
        return repository_url(value)

    def clean_project_image(self, field, size):
        upload = self.cleaned_data.get(field)
        if upload:
            if upload.size > MAX_BYTES:
                raise forms.ValidationError("Выберите обложку размером до 5 МБ.")
            return webp(upload, size)
        return None

    def clean_cover_file(self):
        return self.clean_project_image("cover_file", (640, 640))

    def clean_detail_file(self):
        return self.clean_project_image("detail_file", (960, 480))

    def clean_spotlight_file(self):
        return self.clean_project_image("spotlight_file", (1536, 432))

    def clean_result_url(self):
        value = self.cleaned_data["result_url"]
        if value and urlsplit(value).scheme not in {"https", "http"}:
            raise forms.ValidationError("Укажите ссылку, начинающуюся с https:// или http://.")
        return value


class ProjectCreationForm(ProjectForm):
    submission_id = forms.UUIDField(required=False, initial=uuid4, widget=forms.HiddenInput)
    owner_role = forms.CharField(label="Моя роль", max_length=100, required=False)
