import hashlib
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from .groups import parse_group


class PilotInvitation(models.Model):
    email = models.EmailField("Почта МАИ", unique=True)

    def clean(self):
        self.email = self.email.strip().lower()
        if self.email.rpartition("@")[2] != settings.MAI_EMAIL_DOMAIN:
            raise ValidationError({"email": "Укажите адрес в домене МАИ."})

    def __str__(self):
        return self.email

    class Meta:
        verbose_name = "приглашение в пилот"
        verbose_name_plural = "приглашения в пилот"


def invitation_expiry():
    return timezone.now() + timedelta(hours=48)


class RegistrationInvitation(models.Model):
    digest = models.CharField(max_length=64, unique=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                   verbose_name="Кто создал")
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    expires_at = models.DateTimeField("Действует до", default=invitation_expiry)
    revoked_at = models.DateTimeField("Отозвано", null=True)
    used_at = models.DateTimeField("Использовано", null=True)
    used_by = models.OneToOneField("Membership", on_delete=models.SET_NULL, null=True,
                                   related_name="registration_invitation", verbose_name="Получатель")

    class Meta:
        verbose_name = "приглашение"
        verbose_name_plural = "приглашения"
        default_permissions = ("view",)
        permissions = [("manage_registration_invitation", "Создавать и отзывать ссылки-приглашения")]
        ordering = ["-pk"]

    @staticmethod
    def token_digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    @classmethod
    def create_link(cls, issuer):
        token = secrets.token_urlsafe(32)
        invitation = cls.objects.create(created_by=issuer, digest=cls.token_digest(token))
        return invitation, token

    @property
    def active(self):
        return not self.used_at and not self.revoked_at and self.expires_at > timezone.now()

    def __str__(self):
        return f"Приглашение №{self.pk}"


class Membership(models.Model):
    """An active row admits this user to the MAI pilot."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    is_active = models.BooleanField(default=False)
    class Step(models.TextChoices):
        COMPLETE = "complete", "Регистрация завершена"
        METHOD = "method", "Выбор способа регистрации"
        PROFILE = "profile", "Имя и учебная группа"

    registration_step = models.CharField(max_length=8, choices=Step.choices, default=Step.COMPLETE, editable=False)
    requested_group = models.CharField("Запрос на добавление группы", max_length=80, blank=True)
    show_github = models.BooleanField("Показывать GitHub", default=True)
    show_telegram = models.BooleanField("Показывать Telegram", default=False)
    avatar_revision = models.PositiveBigIntegerField(default=0, editable=False)
    avatar_source = models.CharField("Источник фото", max_length=10, default="auto", choices=[
        ("auto", "Автоматически"), ("upload", "Своё фото"), ("initials", "Инициалы"),
        ("github", "GitHub"), ("telegram", "Telegram"),
    ])

    @cached_property
    def avatar_url(self):
        if self.avatar_source == "upload":
            return reverse("uploaded_avatar", args=[self.pk])
        if self.avatar_source == "initials":
            return ""
        for account in sorted(self.linked_accounts.all(), key=lambda item: item.pk):
            if self.avatar_source in ("auto", account.provider) and (photo := account.photo):
                return photo
        return ""

    def recovery_email(self):
        return self.emails.filter(kind="personal").first() or self.emails.filter(kind="mai").first()

    @cached_property
    def thumbnail_key(self):
        from .thumbnails import digest
        if self.avatar_url:
            return digest(f"avatar:{self.pk}:{self.avatar_revision}:{self.avatar_url}")
        return ""

    @property
    def thumbnail_url(self):
        return reverse("avatar_thumbnail", args=[self.pk, self.thumbnail_key]) if self.thumbnail_key else ""

    @property
    def profile_photo_url(self):
        if self.avatar_source == "upload":
            return self.avatar_url
        return reverse("profile_photo", args=[self.pk, self.thumbnail_key]) if self.thumbnail_key else ""

    class ProjectAlerts(models.TextChoices):
        ALL = "all", "Весь набор в команды"
        MATCH = "match", "Только по навыкам моего профиля"
        OFF = "off", "Не показывать"

    project_alerts = models.CharField("Уведомления о наборе", max_length=8, choices=ProjectAlerts.choices, default=ProjectAlerts.ALL)
    last_seen_opening_id = models.PositiveBigIntegerField(default=0, editable=False)

    def __str__(self):
        return str(self.user)

    class Meta:
        verbose_name = "участник"
        verbose_name_plural = "участники"


class GroupDirectoryEntry(models.Model):
    COURSES = [(n, str(n)) for n in range(1, 5)]
    course = models.PositiveSmallIntegerField("Курс", choices=COURSES)
    code = models.CharField("Полный код группы", max_length=64, unique=True)
    source = models.URLField("Источник")

    def clean(self):
        info = parse_group(self.code)
        if info and info.course != self.course:
            raise ValidationError({"course": "Курс не соответствует коду группы."})
        if info:
            self.code = info.code

    def __str__(self):
        return self.code

    class Meta:
        ordering = ["course", "code"]
        verbose_name = "учебная группа"
        verbose_name_plural = "справочник учебных групп"


class PasswordLoginAttempt(models.Model):
    address_key = models.CharField(max_length=64, db_index=True)
    source = models.CharField(max_length=64, db_index=True)
    created = models.DateTimeField(auto_now_add=True, db_index=True)


class VerifiedEmail(models.Model):
    member = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="emails")
    address = models.EmailField("Адрес", unique=True)
    kind = models.CharField("Тип", max_length=10, choices=[("mai", "Почта МАИ"), ("personal", "Личная почта")])

    class Meta:
        constraints = [models.UniqueConstraint(fields=["member", "kind"], name="one_verified_email_per_kind")]
        verbose_name = "подтверждённая почта"
        verbose_name_plural = "подтверждённые адреса"


class UploadedAvatar(models.Model):
    member = models.OneToOneField(Membership, primary_key=True, on_delete=models.CASCADE)
    image = models.BinaryField()


class CachedThumbnail(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    image = models.BinaryField(default=bytes)
    retry_at = models.DateTimeField(null=True)
    loading = models.BooleanField(default=False, db_default=False)


class EmailCode(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    address = models.EmailField(db_index=True)
    purpose = models.CharField(max_length=12)
    member = models.ForeignKey(Membership, on_delete=models.CASCADE, null=True)
    invitation = models.ForeignKey(RegistrationInvitation, on_delete=models.CASCADE, null=True)
    digest = models.CharField(max_length=64)
    pending_password = models.CharField(max_length=128, blank=True, default="", db_default="")
    created = models.DateTimeField(auto_now_add=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    source = models.CharField(max_length=64, db_index=True)


class MailDelivery(models.Model):
    challenge = models.OneToOneField(EmailCode, primary_key=True, on_delete=models.CASCADE)
    available_at = models.DateTimeField(db_index=True)
    tries = models.PositiveSmallIntegerField(default=0)


class LinkedAccount(models.Model):
    class Provider(models.TextChoices):
        GITHUB = "github", "GitHub"
        TELEGRAM = "telegram", "Telegram"

    member = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="linked_accounts")
    provider = models.CharField(max_length=10, choices=Provider.choices)
    external_id = models.CharField(max_length=128)
    username = models.CharField(max_length=100, blank=True)
    url = models.URLField(blank=True)
    details = models.JSONField(default=dict, blank=True)

    @property
    def photo(self):
        from .providers import photo_url
        if self.provider not in self.Provider:
            return ""
        value = self.photo_value if hasattr(self, "photo_value") else self.details.get("photo")
        return photo_url(value)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "external_id"], name="unique_provider_identity"),
            models.UniqueConstraint(fields=["member", "provider"], name="one_member_link_per_provider"),
        ]
        verbose_name = "внешний аккаунт"
        verbose_name_plural = "внешние аккаунты"


class Skill(models.Model):
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=48)
    category = models.CharField("Направление", max_length=60, default="Другие навыки")

    class Meta:
        ordering = ["id"]
        verbose_name = "навык"
        verbose_name_plural = "навыки"

    def __str__(self):
        return self.name


class ProfileQuerySet(models.QuerySet):
    def active(self):
        return self.filter(member__is_active=True, member__user__is_active=True)


class Profile(models.Model):
    objects = ProfileQuerySet.as_manager()
    SEEKING = [("internship", "Ищу стажировку"), ("job", "Ищу работу"), ("project", "Ищу команду")]
    member = models.OneToOneField(Membership, on_delete=models.CASCADE)
    name = models.CharField("Имя и фамилия", max_length=100)
    study_group = models.CharField("Группа или курс", max_length=64, blank=True)
    is_graduate = models.BooleanField("Я выпускник МАИ", default=False)
    graduation_year = models.PositiveSmallIntegerField("Год выпуска", blank=True, null=True,
        validators=[MinValueValidator(1930), MaxValueValidator(2100)])
    map_photo = models.BooleanField("Показывать фото на карте при приближении", default=False)
    study_year = models.PositiveSmallIntegerField("Курс", choices=[(n, str(n)) for n in range(1, 7)], null=True, blank=True)
    desired_role = models.CharField("Желаемая роль", max_length=120, blank=True)
    seeks_internship = models.BooleanField("Ищу стажировку", default=False)
    seeks_job = models.BooleanField("Ищу работу", default=False)
    seeks_project = models.BooleanField("Ищу команду", default=False)
    skills = models.ManyToManyField(Skill, verbose_name="Навыки", blank=True)
    github_url = models.URLField("GitHub", blank=True)
    telegram_username = models.CharField("Telegram", max_length=32, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        verbose_name = "профиль"
        verbose_name_plural = "профили"

    def __str__(self):
        return self.name

    @property
    def group_info(self):
        return parse_group(self.study_group)

    @property
    def seeking_labels(self):
        return [label for key, label in self.SEEKING if getattr(self, "seeks_" + key)]

    @property
    def current_job(self):
        # public_jobs is ordered with the owner's selected current workplace first.
        return self.public_jobs[0] if self.public_jobs and self.public_jobs[0].is_current else None

    @property
    def matching_job(self):
        return next((job for job in self.public_jobs if getattr(job, "matches_work", False)), None)

    def save(self, *args, **kwargs):
        changed = kwargs.get("update_fields")
        info = self.group_info
        if info and (changed is None or "study_group" in changed or "study_year" in changed):
            self.study_group, self.study_year = info.code, info.course
            if changed is not None:
                kwargs["update_fields"] = set(changed) | {"study_group", "study_year"}
        super().save(*args, **kwargs)

    @property
    def telegram_url(self):
        if not self.member.show_telegram:
            return ""
        manual = f"https://t.me/{self.telegram_username}" if self.telegram_username else ""
        return self.linked_urls.get("telegram", manual)

    @cached_property
    def linked_urls(self):
        return {account.provider: account.url for account in self.member.linked_accounts.all()}

    @property
    def social_links(self):
        urls = {"github": self.linked_urls.get("github", self.github_url) if self.member.show_github else "",
                "telegram": self.telegram_url}
        return [{"key": key, "label": label, "url": urls[key]}
                for key, label in LinkedAccount.Provider.choices if urls.get(key)]

    @property
    def initials(self):
        return "".join(word[0].upper() for word in self.name.split()[:2])

    def map_avatar_for(self, viewer):
        if self.map_photo or (viewer is not None and self.member_id == viewer.pk):
            return self.member.thumbnail_url
        return ""


class Project(models.Model):
    owner = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name="owned_projects")
    submission_id = models.UUIDField(null=True, editable=False)
    title = models.CharField("Название проекта", max_length=140)
    description = models.TextField("Что получилось", max_length=1200)
    technologies = models.ManyToManyField(Skill, verbose_name="Стек проекта", related_name="projects_using", blank=True)
    result_url = models.URLField("Ссылка на работу", max_length=500, blank=True)
    repository_url = models.URLField("Ссылка на репозиторий", max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now, null=True, editable=False)

    @cached_property
    def repository(self):
        from projects.covers import repository_url
        return repository_url(self.repository_url or self.result_url)

    @property
    def cover_url(self):
        from projects.covers import available_repository_covers, cover_version
        if hasattr(self, "cover"):
            version = self.cover.digest
        elif self.repository:
            version = cover_version(self.repository)
            available = getattr(self, "has_cached_cover", None)
            if available is None:
                available = available_repository_covers().filter(pk=version).exists()
            if not available:
                return ""
        else:
            return ""
        return reverse("projects:cover", args=[self.pk, version])

    class Meta:
        verbose_name = "проект"
        verbose_name_plural = "проекты"
        constraints = [
            models.UniqueConstraint(fields=["owner", "submission_id"], condition=models.Q(submission_id__isnull=False),
                                    name="one_project_per_submission"),
        ]

    def __str__(self):
        return self.title


class Contribution(models.Model):
    role = models.CharField("Роль в команде", max_length=100, blank=True, default="")
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name="contributions")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="contributions")
    text = models.TextField("Мой вклад", max_length=800)

    class Meta:
        ordering = ["-pk"]
        constraints = [models.UniqueConstraint(fields=["profile", "project"], name="one_contribution_per_member")]


class WorkExperience(models.Model):
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name="jobs")
    organization = models.CharField("Компания или команда", max_length=150)
    company_key = models.CharField(max_length=80, blank=True, editable=False, db_index=True)
    role = models.CharField("Должность или роль", max_length=120)
    is_current = models.BooleanField("Работаю здесь сейчас", default=True)
    is_primary = models.BooleanField("Показывать возле ника", default=False)
    is_visible = models.BooleanField("Показывать участникам клуба", default=True)
    can_tell = models.BooleanField("Могу рассказать о компании", default=False)
    can_refer = models.BooleanField("Могу рассмотреть запрос на реферал", default=False)
    start = models.DateField("Месяц начала", blank=True, null=True)
    end = models.DateField("Месяц окончания", blank=True, null=True)
    description = models.TextField("Задачи и результаты", max_length=2000, blank=True)

    @property
    def company(self):
        from .companies import directory
        return directory().by_id.get(self.company_key, {})

    @property
    def company_name(self):
        return self.company.get("name", self.organization)

    def save(self, *args, **kwargs):
        from .companies import directory
        fields = kwargs.get("update_fields")
        if fields is None or "organization" in fields:
            self.company_key = directory().key(self.organization)
            if fields is not None:
                kwargs["update_fields"] = {*fields, "company_key"}
        super().save(*args, **kwargs)

    class Meta:
        ordering = ["-is_current", "-is_primary", models.F("start").desc(nulls_last=True), "-pk"]
        verbose_name = "место работы"
        verbose_name_plural = "опыт работы"
        constraints = [
            models.CheckConstraint(condition=models.Q(end__isnull=True) | models.Q(end__gte=models.F("start")), name="valid_job_period"),
            models.CheckConstraint(condition=models.Q(is_current=False) | models.Q(end__isnull=True), name="current_job_has_no_end"),
            models.CheckConstraint(condition=models.Q(can_refer=False) | models.Q(is_current=True), name="referral_at_current_job"),
            models.CheckConstraint(condition=models.Q(is_primary=False) | models.Q(is_current=True, is_visible=True), name="primary_job_is_public_current"),
            models.UniqueConstraint(fields=["profile"], condition=models.Q(is_primary=True), name="one_primary_job_per_profile"),
        ]


class SkillSuggestion(models.Model):
    member = models.ForeignKey(Membership, on_delete=models.CASCADE)
    name = models.CharField("Название навыка", max_length=48)
    key = models.CharField(max_length=180, unique=True)
    category = models.CharField("Направление", max_length=60)
    reason = models.CharField("Где применяется", max_length=240, blank=True)
    status = models.CharField("Статус", max_length=12, default="pending", choices=[
        ("pending", "На рассмотрении"), ("approved", "Добавлен"), ("rejected", "Отклонён"),
    ])

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "предложение навыка"
        verbose_name_plural = "предложения навыков"
