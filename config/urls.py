from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import include, path

from club import accounts, connections, invitations, passwords, registration
from club.models import LinkedAccount

urlpatterns = [
    path("admin/", admin.site.urls),
    path("invite/open/", invitations.open_link, name="invitation_open"),
    path("invite/", invitations.accept, name="invitation_accept"),
    path("invite/code/", invitations.confirm, name="invitation_code"),
    path("register/", accounts.register, name="register"),
    path("register/method/", registration.method, name="registration_method"),
    path("register/email/", registration.confirm_personal, name="registration_email"),
    path("register/profile/", registration.profile, name="registration_profile"),
    path("login/", passwords.sign_in, name="login"),
    path("login/password/", passwords.sign_in, name="password_login"),
    path("login/recover/", passwords.reset_start, name="reset_start"),
    path("login/recover/code/", passwords.reset_code, name="reset_code"),
    path("login/recover/password/", passwords.reset_finish, name="reset_finish"),
    path("login/code/", accounts.login_code, name="login_code"),
    path("account/", accounts.account_settings, name="account"),
    path("account/settings/", accounts.account_settings, name="account_settings"),
    path("account/project-alerts/", accounts.project_alerts, name="project_alerts"),
    path("account/email/", accounts.backup_start, name="backup_start"),
    path("account/email/confirm-owner/", accounts.backup_reauth, name="backup_reauth"),
    path("account/email/code/", accounts.backup_code, name="backup_code"),
    path("account/password/", passwords.change_password, name="change_password"),
    path("logout/", LogoutView.as_view(next_page="login"), name="logout"),
    path("projects/", include("projects.urls")),
    path("", include("club.urls")),
]

for provider in LinkedAccount.Provider.values:
    if provider in ("github", "telegram"):
        for intent in ("login", "register"):
            urlpatterns.append(path(f"{intent}/{provider}/", connections.public_connect,
                                    {"provider": provider, "intent": intent}, name=f"{provider}_{intent}"))
    for action in (connections.connect, connections.callback, connections.disconnect, connections.visibility):
        urlpatterns.append(path(f"account/{provider}/{action.__name__}/", action,
                                {"provider": provider}, name=f"{provider}_{action.__name__}"))
