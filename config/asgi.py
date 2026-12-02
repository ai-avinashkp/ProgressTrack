"""ASGI entry point — serves the whole site, and the live event stream.

Development, with live updates:

    DJANGO_SETTINGS_MODULE=config.settings.dev uv run uvicorn config.asgi:application --reload

runserver still works for everything else; the bell then polls every 60 s.

GET /events/ goes to apps.notifications.stream.event_stream *before* Django:
inside Django every request holds a thread of its own until its response
ends, and a stream never ends (see that module's docstring).
"""

import os

from django.conf import settings
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

django_application = get_asgi_application()

if settings.DEBUG:
    # runserver serves /static/ itself; uvicorn doesn't. Development only —
    # production static files come from the web server (Phase 10).
    from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler

    django_application = ASGIStaticFilesHandler(django_application)

# Imported after setup: it loads models.
from apps.notifications.stream import EVENTS_PATH, event_stream  # noqa: E402


async def application(scope, receive, send):
    if scope["type"] == "http" and scope["path"] == EVENTS_PATH:
        return await event_stream(scope, receive, send)
    return await django_application(scope, receive, send)
