"""Test settings. Fast, hermetic, no external services."""

from .base import *
from .base import BASE_DIR

DEBUG = False
SECRET_KEY = "test-only-not-a-secret"  # noqa: S105
ALLOWED_HOSTS = ["testserver", "localhost"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# Tasks run inline so their side effects are assertable without a worker.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

# No Redis dependency in tests. LocMem is per-process; rate-limit tests that need
# real shared state should clear the cache in a fixture rather than assume it.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
SESSION_ENGINE = "django.contrib.sessions.backends.db"

# No Redis pub/sub in tests; live.publish is exercised with a fake client.
LIVE_EVENTS_ENABLED = False

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# Argon2 is deliberately slow. Tests create hundreds of users; MD5 makes the
# suite usable and is never reachable outside this module.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

MEDIA_ROOT = BASE_DIR / "tests" / "_media"
