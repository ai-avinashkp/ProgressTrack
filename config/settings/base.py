"""Settings shared by every environment.

Never import this module directly — use one of config.settings.{dev,prod,test},
selected via DJANGO_SETTINGS_MODULE.
"""

from pathlib import Path

import environ
from celery.schedules import crontab

# config/settings/base.py -> config/settings -> config -> repo root
BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

# Local apps land here as each phase is built (see references/todo.md).
LOCAL_APPS = [
    "apps.core",
    "apps.accounts",
    "apps.projects",
    "apps.tasks",
    "apps.reviews",
    "apps.notifications",
    "apps.dashboard",
]

INSTALLED_APPS = [*DJANGO_APPS, *LOCAL_APPS]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.notifications.context_processors.notifications",
            ],
        },
    },
]


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
# SQLite is written by both the web process and the Celery worker, so WAL and a
# busy timeout are mandatory, not optional. Pragmas are applied per-connection in
# apps.core.apps via the connection_created signal.

DATABASES = {
    "default": env.db_url(
        "DATABASE_URL",
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
    )
}


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
# Set before the first migration was ever run. Changing it now would be a rebuild,
# not a migration.

AUTH_USER_MODEL = "accounts.User"

# Argon2 first: it is the recommended hasher and the one new passwords get.
# The rest stay listed so existing hashes remain verifiable.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "dashboard:home"
LOGOUT_REDIRECT_URL = "accounts:login"


# ---------------------------------------------------------------------------
# Internationalization
# ---------------------------------------------------------------------------
# Employees are remote. Store everything in UTC and render in User.timezone.

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True


# ---------------------------------------------------------------------------
# Static & media
# ---------------------------------------------------------------------------
# static/css/app.css is hand-written — no build step, no Node.
# static/vendor/ holds pinned HTMX / Alpine / EasyMDE — no CDN, so CSP stays tight.

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# Screenshots are permission-checked evidence, not public files. MEDIA_URL exists
# for dev convenience only; production serves uploads through a policy-checked
# view (see references/architecture.md §8).
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"


# ---------------------------------------------------------------------------
# Redis / Celery
# ---------------------------------------------------------------------------
# Native redis-server (systemd). Logical DBs: 0 broker, 1 results, 2 cache.

REDIS_URL = env("REDIS_URL", default="redis://127.0.0.1:6379")

CELERY_BROKER_URL = f"{REDIS_URL}/0"
CELERY_RESULT_BACKEND = f"{REDIS_URL}/1"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
# acks_late + reject_on_worker_lost: a task that dies mid-flight is redelivered
# rather than lost. Every task must therefore be idempotent.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_TIME_LIMIT = 300
CELERY_TASK_SOFT_TIME_LIMIT = 240
# If the broker is down, give up quickly; apps/core/queue.py then runs the job inline.
CELERY_BROKER_CONNECTION_TIMEOUT = 2
CELERY_TASK_PUBLISH_RETRY_POLICY = {
    "max_retries": 1,
    "interval_start": 0,
    "interval_step": 0.5,
    "interval_max": 0.5,
}

# Beat. Every job is idempotent, so a run repeated after a restart is harmless.
# Times are UTC (CELERY_TIMEZONE); the digest runs hourly and picks recipients
# whose *local* hour is DIGEST_HOUR.
CELERY_BEAT_SCHEDULE = {
    "sweep-overdue-tasks": {
        "task": "apps.tasks.tasks.sweep_overdue_tasks",
        "schedule": crontab(minute=5),
    },
    "daily-digest": {
        "task": "apps.notifications.tasks.daily_digest",
        "schedule": crontab(minute=0),
    },
    "stale-update-reminder": {
        "task": "apps.tasks.tasks.stale_update_reminder",
        "schedule": crontab(minute=30, hour=9),
    },
    "purge-expired-tokens": {
        "task": "apps.accounts.tasks.purge_expired_tokens",
        "schedule": crontab(minute=15, hour=3),
    },
    "cleanup-orphan-media": {
        "task": "apps.tasks.tasks.cleanup_orphan_media",
        "schedule": crontab(minute=45, hour=3, day_of_week="sun"),
    },
}
# Beat's last-run bookkeeping (a shelve file; gitignored). Losing it is harmless.
CELERY_BEAT_SCHEDULE_FILENAME = str(BASE_DIR / "celerybeat-schedule")

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": f"{REDIS_URL}/2",
    }
}

# cached_db, but a dead or full Redis degrades to database-only sessions instead
# of 500s (apps/core/sessions.py).
SESSION_ENGINE = "apps.core.sessions"

# Live delivery over SSE (architecture.md §5.5.1). The stream needs an ASGI
# server (uvicorn); under runserver the page polls every 60 s instead.
LIVE_EVENTS_ENABLED = env.bool("LIVE_EVENTS_ENABLED", default=True)
#: Streams are closed and re-authenticated (by EventSource reconnecting) this often.
LIVE_MAX_STREAM_SECONDS = 30 * 60


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------

DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@epp.local")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# Links in emails sent by the worker, which has no request to build them from.
SITE_URL = env("SITE_URL", default="http://localhost:8000").rstrip("/")


# ---------------------------------------------------------------------------
# Application rules
# ---------------------------------------------------------------------------
# The tunable halves of the assignment checks in references/architecture.md §7.

MAX_ACTIVE_TASKS_PER_EMPLOYEE = env.int("MAX_ACTIVE_TASKS_PER_EMPLOYEE", default=5)
MAX_SCREENSHOTS_PER_UPDATE = env.int("MAX_SCREENSHOTS_PER_UPDATE", default=10)
MAX_SCREENSHOT_BYTES = env.int("MAX_SCREENSHOT_BYTES", default=5 * 1024 * 1024)
MAX_SCREENSHOT_DIMENSION = env.int("MAX_SCREENSHOT_DIMENSION", default=4096)
#: Submitted updates per person per task per hour (§7, submission rule 7).
MAX_UPDATES_PER_TASK_PER_HOUR = env.int("MAX_UPDATES_PER_TASK_PER_HOUR", default=4)
#: Hours one update may claim — a day's work, not a week's.
MAX_HOURS_PER_UPDATE = 24
ALLOWED_SCREENSHOT_TYPES = ["image/png", "image/jpeg", "image/webp"]

EMAIL_VERIFICATION_TOKEN_HOURS = 24
PASSWORD_RESET_TOKEN_HOURS = 1
LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60

# Abuse limits on anonymous endpoints (apps/core/ratelimit.py; fail open if Redis is down).
#: New accounts per client IP per hour.
REGISTRATIONS_PER_IP_PER_HOUR = env.int("REGISTRATIONS_PER_IP_PER_HOUR", default=5)
#: Password-reset and verification emails per address per hour, and per IP per hour.
ACCOUNT_EMAILS_PER_ADDRESS_PER_HOUR = 3
ACCOUNT_EMAILS_PER_IP_PER_HOUR = 10

# Scheduled jobs (CELERY_BEAT_SCHEDULE).
#: Days without an update on an in-progress task before its holder is reminded.
STALE_UPDATE_DAYS = env.int("STALE_UPDATE_DAYS", default=3)
#: Local hour (0-23, recipient's timezone) the manager digest goes out.
DIGEST_HOUR = env.int("DIGEST_HOUR", default=8)
#: Used/expired auth tokens are kept this long, for investigating a bad reset.
TOKEN_RETENTION_DAYS = 7
#: Unreferenced screenshot files younger than this are left alone (upload in flight).
ORPHAN_MEDIA_GRACE_HOURS = 24


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------
# Cap what Django will buffer at all, independent of per-image validation.

DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 500


# ---------------------------------------------------------------------------
# Security defaults (dev relaxes these; prod tightens them further)
# ---------------------------------------------------------------------------

X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # HTMX reads the token from the cookie
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
# `security` is deliberately separate: auth failures and permission denials are
# an audit trail, and must not be lost in application noise.

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "security": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
