"""Root URL configuration.

App URLconfs are wired in as each phase lands (see references/todo.md).
"""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from apps.notifications import stream

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("apps.accounts.urls")),
    path("projects/", include("apps.projects.urls")),
    path("tasks/", include("apps.tasks.urls")),
    path("reviews/", include("apps.reviews.urls")),
    path("notifications/", include("apps.notifications.urls")),
    # Live delivery: the one async view, and its polling fallback.
    path("events/", stream.events, name="events"),
    path("events/poll/", stream.poll, name="events_poll"),
    path("", include("apps.dashboard.urls")),
]

handler403 = "apps.core.views.permission_denied"

if settings.DEBUG:
    # No static(MEDIA_URL) route, even in development: uploads are evidence and
    # are served only by tasks:screenshot, which checks the policy first. Dev
    # behaving like production is the point (references/architecture.md §8).
    urlpatterns += [path("__debug__/", include("debug_toolbar.urls"))]
