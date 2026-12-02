"""Local development. The default â see .claude/settings.json."""

from .base import *
from .base import INSTALLED_APPS, MIDDLEWARE, env

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

# The "terminal-based backend" for the prototype: every message is printed in full
# to the console of whichever process sends it — the Celery worker, or runserver
# when CELERY_EAGER=True. Registration, verification, and password reset are all
# exercisable with no SMTP server.
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

INSTALLED_APPS += ["debug_toolbar"]
MIDDLEWARE.insert(0, "debug_toolbar.middleware.DebugToolbarMiddleware")
INTERNAL_IPS = ["127.0.0.1"]

# Toolbar panels fire once per HTMX swap, which makes partial responses unreadable.
DEBUG_TOOLBAR_CONFIG = {
    "SHOW_TOOLBAR_CALLBACK": lambda request: DEBUG and not request.headers.get("HX-Request"),
}

# Escape hatch for working without a worker running: tasks execute inline.
# Off by default â the point of dev is to exercise the real broker.
if env.bool("CELERY_EAGER", default=False):
    CELERY_TASK_ALWAYS_EAGER = True
    CELERY_TASK_EAGER_PROPAGATES = True
