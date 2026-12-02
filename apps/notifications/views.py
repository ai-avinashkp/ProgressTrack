"""The bell's page: your notifications, opening one, marking them read.

Every query starts from Notification.objects.for_user(request.user), and the
per-item view runs policy.can_view_notification — someone else's notification
is a 404/403, never a redirect into their work.
"""

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.timezone import now
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.mixins import policy_required

from .models import Notification
from .services import mark_read

PER_PAGE = 25


@login_required
@require_http_methods(["GET"])
def notification_list(request):
    mine = Notification.objects.for_user(request.user).select_related("actor")
    page = Paginator(mine, PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "notifications/list.html", {"page_obj": page})


@login_required
@policy_required(policy.can_view_notification, model=Notification)
@require_http_methods(["POST"])
def notification_open(request, notification):
    """Mark it read and go where it points. The destination runs its own policy."""
    if notification.read_at is None:
        notification.read_at = now()
        notification.save(update_fields=["read_at"])
    # The link is written by the server, but a redirect is checked regardless.
    if not url_has_allowed_host_and_scheme(
        notification.link, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ) or not notification.link.startswith("/"):
        return redirect("notifications:list")
    return redirect(notification.link)


@login_required
@require_http_methods(["POST"])
def mark_all_read(request):
    mark_read(Notification.objects.for_user(request.user))
    return redirect("notifications:list")
