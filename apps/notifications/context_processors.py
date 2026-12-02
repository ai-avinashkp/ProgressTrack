"""The bell's unread count, on every page.

One indexed COUNT (partial index `notif_unread`). Not cached: a per-user cache
entry would need invalidating from the worker on every new notification, and
the live stream (Phase 8 step 4) will push changes instead.
"""

from .services import unread_count


def notifications(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {"unread_notifications": unread_count(user)}
