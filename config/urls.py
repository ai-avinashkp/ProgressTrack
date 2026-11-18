"""Root URL configuration.

App URLconfs are wired in as each phase lands (see references/todo.md).
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("apps.accounts.urls")),
    path("projects/", include("apps.projects.urls")),
    path("tasks/", include("apps.tasks.urls")),
    path("", include("apps.dashboard.urls")),
]

handler403 = "apps.core.views.permission_denied"

if settings.DEBUG:
    # Dev-only convenience. Production serves uploads through a policy-checked
    # view instead — an unguarded MEDIA_URL makes every screenshot public to
    # anyone with the URL (references/architecture.md §8).
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += [path("__debug__/", include("debug_toolbar.urls"))]
