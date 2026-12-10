import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.core.management.utils import get_random_secret_key


BASE_DIR = Path(__file__).resolve().parent.parent
ENVIRONMENT = os.getenv("DJANGO_ENV", "development" if os.getenv("DJANGO_DEBUG") == "1" else "production")
if ENVIRONMENT not in {"development", "production"}:
    raise ImproperlyConfigured("DJANGO_ENV must be development or production.")
PRODUCTION = ENVIRONMENT == "production"
if PRODUCTION and os.getenv("DJANGO_DEBUG") == "1":
    raise ImproperlyConfigured("Disable DJANGO_DEBUG in production.")
DEBUG = not PRODUCTION
instance_flag = os.getenv("CLUB_DEMO", "0")
if instance_flag not in {"0", "1"}:
    raise ImproperlyConfigured("Set CLUB_DEMO to 0 (main) or 1 (demo).")
DEMO_MODE = instance_flag == "1"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("Set DJANGO_SECRET_KEY or use DJANGO_DEBUG=1 locally.")
    secret_path = BASE_DIR / (".local-secret-demo" if DEMO_MODE else ".local-secret")
    try:
        with secret_path.open("x", encoding="utf-8") as secret_file:
            secret_file.write(get_random_secret_key())
    except FileExistsError:
        pass
    SECRET_KEY = secret_path.read_text(encoding="utf-8")

ALLOWED_HOSTS = [host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",") if host.strip()]
if PRODUCTION and (not os.getenv("DJANGO_ALLOWED_HOSTS") or not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS):
    raise ImproperlyConfigured("Set DJANGO_ALLOWED_HOSTS to your production hostnames.")
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
INSTALLED_APPS = [
    "config.admin.ClubAdminConfig", "django.contrib.messages",
    "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.staticfiles", "club", "projects",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    *(["whitenoise.middleware.WhiteNoiseMiddleware"] if PRODUCTION else []),
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "config.products.product_switcher",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
main_db = (BASE_DIR / os.getenv("DJANGO_DB_PATH", "db.sqlite3")).resolve()
demo_db = (BASE_DIR / os.getenv("DJANGO_DEMO_DB_PATH", "demo.sqlite3")).resolve()
DB_ENGINE = os.getenv("CLUB_DB_ENGINE", "postgresql" if PRODUCTION else "sqlite")
if DB_ENGINE == "postgresql":
    pg_vars = {"NAME": "PGDATABASE", "USER": "PGUSER", "PASSWORD": "PGPASSWORD", "HOST": "PGHOST", "PORT": "PGPORT"}
    missing = [key for key in pg_vars.values() if not os.getenv(key)]
    if missing:
        raise ImproperlyConfigured("PostgreSQL requires: " + ", ".join(missing))
    if not os.environ["PGPORT"].isascii() or not os.environ["PGPORT"].isdecimal() or not 1 <= int(os.environ["PGPORT"]) <= 65535:
        raise ImproperlyConfigured("PGPORT must be a TCP port from 1 to 65535.")
    DATABASES = {"default": {"ENGINE": "django.db.backends.postgresql", **{
        field: os.environ[key] for field, key in pg_vars.items()
    }}}
elif DB_ENGINE == "sqlite":
    if main_db == demo_db or (main_db.is_file() and demo_db.is_file() and main_db.samefile(demo_db)):
        raise ImproperlyConfigured("DJANGO_DB_PATH and DJANGO_DEMO_DB_PATH must refer to separate SQLite files.")
    if PRODUCTION and DEMO_MODE and not demo_db.is_file():
        raise ImproperlyConfigured("Restore the existing demo SQLite backup at DJANGO_DEMO_DB_PATH before startup.")
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3", "NAME": demo_db if DEMO_MODE else main_db,
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 10},
    }}
else:
    raise ImproperlyConfigured("CLUB_DB_ENGINE must be sqlite or postgresql.")
LOGIN_URL = "login"
CLUB_PUBLIC_URL = os.getenv("CLUB_PUBLIC_URL", "").rstrip("/")
LOGIN_REDIRECT_URL = "home"
if DEMO_MODE:
    # Cookies are shared across ports on localhost. Keep the existing main-site cookie names.
    SESSION_COOKIE_NAME = "mai_demo_sessionid"
    CSRF_COOKIE_NAME = "mai_demo_csrftoken"
    MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_REFERRER_POLICY = "same-origin"
SECURE_SSL_REDIRECT = PRODUCTION
SECURE_HSTS_SECONDS = 31536000 if PRODUCTION else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = PRODUCTION and os.getenv("DJANGO_HSTS_SUBDOMAINS") == "1"
SECURE_HSTS_PRELOAD = SECURE_HSTS_INCLUDE_SUBDOMAINS and os.getenv("DJANGO_HSTS_PRELOAD") == "1"
TRUST_PROXY = PRODUCTION and os.getenv("DJANGO_TRUST_PROXY_HTTPS") == "1"
if TRUST_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_TRUSTED_ORIGINS = [s.strip() for s in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if s.strip()]
LANGUAGE_CODE = "ru"
TIME_ZONE = "Europe/Moscow"
USE_TZ = True
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / os.getenv("DJANGO_STATIC_ROOT", "staticfiles")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

MAI_EMAIL_DOMAIN = os.getenv("MAI_EMAIL_DOMAIN", "mai.education").strip().lower()
EMAIL_HOST = os.getenv("SMTP_HOST", "")
EMAIL_PORT = int(os.getenv("SMTP_PORT", "587"))
EMAIL_HOST_USER = os.getenv("SMTP_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("SMTP_PASSWORD", "")
EMAIL_USE_SSL = os.getenv("SMTP_SSL") == "1"
EMAIL_USE_TLS = os.getenv("SMTP_TLS", "0" if EMAIL_USE_SSL else "1") == "1"
EMAIL_TIMEOUT = int(os.getenv("SMTP_TIMEOUT", "10"))
if not 1 <= EMAIL_TIMEOUT <= 60 or (EMAIL_USE_SSL and EMAIL_USE_TLS):
    raise ImproperlyConfigured("Set SMTP_TIMEOUT to 1–60 seconds and choose at most one of TLS and SSL.")
QUEUE_EMAIL = os.getenv("QUEUE_EMAIL", "1" if PRODUCTION else "0") == "1"
if PRODUCTION and not QUEUE_EMAIL:
    raise ImproperlyConfigured("Set QUEUE_EMAIL=1 and run the mail worker in production.")
DEFAULT_FROM_EMAIL = os.getenv("SMTP_FROM", EMAIL_HOST_USER or "club@localhost")
EMAIL_BACKEND = ("django.core.mail.backends.filebased.EmailBackend" if DEBUG and not EMAIL_HOST
                 else "django.core.mail.backends.smtp.EmailBackend")
EMAIL_FILE_PATH = BASE_DIR / (".local-mail-demo" if DEMO_MODE else ".local-mail")
LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "formatters": {"standard": {"format": "{asctime} {levelname} {name} {message}", "style": "{"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "standard"}},
    "filters": {"path_only": {"()": "config.logging.RequestPathFilter"}},
    "loggers": {
        "django.server": {"handlers": ["stderr"], "filters": ["path_only"], "level": "INFO", "propagate": False},
        "django": {"handlers": ["stderr"], "level": "INFO", "propagate": False},
        "club": {"handlers": ["stderr"], "level": "INFO", "propagate": False},
    },
}
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "")
GITHUB_CALLBACK_URL = os.getenv("GITHUB_CALLBACK_URL", "")
TELEGRAM_CLIENT_ID = os.getenv("TELEGRAM_CLIENT_ID", "")
TELEGRAM_CLIENT_SECRET = os.getenv("TELEGRAM_CLIENT_SECRET", "")
TELEGRAM_CALLBACK_URL = os.getenv("TELEGRAM_CALLBACK_URL", "")
PASSWORD_HASHERS = [
    "club.password_policy.ClubArgon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 15}},
    {"NAME": "club.password_policy.MaximumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "club.password_policy.MemberSimilarityValidator"},
]
DEFAULT_EXCEPTION_REPORTER_FILTER = "club.password_policy.CredentialExceptionFilter"
