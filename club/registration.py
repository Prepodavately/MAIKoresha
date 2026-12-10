from django import forms
from django.contrib import messages
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .accounts import CodeForm, PersonalEmailForm, begin, resend
from .email_codes import LIFETIME, CodeError, consume
from .models import EmailCode, GroupDirectoryEntry, Membership, Profile
from .signin import cancel_registration_password, enter_account, pending_member, registration_page


class RegistrationForm(PersonalEmailForm):
    password = forms.CharField(label="Пароль", strip=False, help_text="От 15 до 256 символов. Можно использовать пробелы.",
                               widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def __init__(self, user, *args):
        super().__init__(*args)
        self.user = user

    def clean_password(self):
        password = self.cleaned_data["password"]
        self.user.proposed_personal_email = self.cleaned_data.get("email")
        validate_password(password, self.user)
        return password


@never_cache
@sensitive_post_parameters("password")
@require_http_methods(["GET", "POST"])
def method(request):
    member = pending_member(request)
    if not member or member.registration_step != Membership.Step.METHOD:
        return registration_page(member)
    form = RegistrationForm(member.user, request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        # Reserve the challenge before hashing, outside the global mail-rate lock.
        placeholder = make_password(None)
        try:
            key = begin(request, form.cleaned_data["email"], "register", member, pending_password=placeholder)
        except CodeError as exc:
            form.add_error(None, str(exc))
        else:
            EmailCode.objects.filter(pk=key, pending_password=placeholder).update(pending_password=make_password(form.cleaned_data["password"]))
            request.session.pop("registration_password", None)
            return redirect("registration_email")
    return render(request, "registration_method.html", {"form": form})


@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def confirm_personal(request):
    member = pending_member(request, lock=request.method == "POST")
    if not member or member.registration_step != Membership.Step.METHOD:
        return registration_page(member)
    challenge = EmailCode.objects.filter(pk=request.session.get("register_code"), member=member, purpose="register").first()
    if not challenge or challenge.created <= timezone.now() - LIFETIME or challenge.attempts >= 5:
        cancel_registration_password(request)
        messages.info(request, "Подтверждение завершилось. Введите личную почту и пароль ещё раз.")
        return redirect("registration_method")
    # Resume a live registration opened before the challenge-bound hash migration.
    legacy = request.session.pop("registration_password", None)
    if legacy and not challenge.pending_password and challenge.digest:
        EmailCode.objects.filter(pk=challenge.pk, pending_password="").exclude(digest="").update(pending_password=legacy)
        challenge.refresh_from_db()
    if not challenge.pending_password:
        request.session.pop("register_code", None)
        return redirect("registration_method")
    form = CodeForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if "cancel" in request.POST:
            cancel_registration_password(request)
            return redirect("registration_method")
        if request.POST.get("resend"):
            return resend(request, challenge, member, "registration_email")
        if form.is_valid():
            user = consume(challenge.pk, "register", form.cleaned_data["code"], member)
            if user:
                request.session.pop("register_code")
                member.registration_step = Membership.Step.PROFILE
                member.save(update_fields=["registration_step"])
                return registration_page(member)
            form.add_error("code", "Код неверен или больше не действует. Проверьте адрес и запросите новый код.")
    return render(request, "mail_code.html", {
        "form": form, "address": challenge.address, "backup": True, "cancel_registration": True,
    })


class StudentForm(forms.Form):
    first_name = forms.CharField(label="Имя", max_length=99, widget=forms.TextInput(attrs={"autocomplete": "given-name"}))
    last_name = forms.CharField(label="Фамилия", max_length=99, widget=forms.TextInput(attrs={"autocomplete": "family-name"}))
    course = forms.TypedChoiceField(label="Курс", coerce=int, choices=[("", "Выберите курс"), *GroupDirectoryEntry.COURSES])
    group = forms.ChoiceField(label="Учебная группа", error_messages={"invalid_choice": "Выберите группу своего курса."})

    def __init__(self, directory, *args):
        super().__init__(*args)
        course = self.data.get("course", "")
        if self.is_bound:
            choices = [(code, code) for code in directory.get(course, [])]
        else:
            choices = [(f"{year} курс", [(code, code) for code in codes]) for year, codes in directory.items()]
        self.fields["group"].choices = [("", "Выберите группу"), *choices]

    def clean(self):
        data = super().clean()
        if len(f'{data.get("first_name", "")} {data.get("last_name", "")}') > 100:
            raise forms.ValidationError("Имя и фамилия вместе должны занимать до 100 символов.")
        return data


class MissingGroupForm(forms.Form):
    course = forms.ChoiceField(label="Курс", choices=GroupDirectoryEntry.COURSES)
    code = forms.CharField(label="Полный код вашей группы", max_length=64)


@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def profile(request):
    member = pending_member(request, lock=request.method == "POST")
    if not member or member.registration_step != Membership.Step.PROFILE:
        return registration_page(member)
    directory = {str(year): [] for year, _ in GroupDirectoryEntry.COURSES}
    for year, code in GroupDirectoryEntry.objects.values_list("course", "code"):
        directory[str(year)].append(code)
    reporting = request.method == "POST" and "report_missing" in request.POST
    missing = MissingGroupForm(request.POST if reporting else None, prefix="missing")
    form = StudentForm(directory, request.POST if request.method == "POST" and not reporting else None)
    if reporting and missing.is_valid():
        member.requested_group = f'{missing.cleaned_data["course"]} курс · {missing.cleaned_data["code"]}'
        member.save(update_fields=["requested_group"])
        return redirect("registration_profile")
    if form.is_bound and form.is_valid():
        data = form.cleaned_data
        group = GroupDirectoryEntry.objects.select_for_update().filter(code=data["group"], course=data["course"]).first()
        if group:
            user = member.user
            user.first_name, user.last_name = data["first_name"], data["last_name"]
            user.save(update_fields=["first_name", "last_name"])
            Profile.objects.create(member=member, name=user.get_full_name(), study_group=group.code, study_year=group.course)
            member.registration_step = Membership.Step.COMPLETE
            member.requested_group = ""
            member.save(update_fields=["registration_step", "requested_group"])
            request.session["welcome_member"] = member.pk
            return enter_account(request, member)
        form.add_error("group", "Справочник обновился. Выберите группу ещё раз.")
    return render(request, "registration_profile.html", {
        "form": form, "directory": directory, "missing": missing, "requested_group": member.requested_group,
    })
