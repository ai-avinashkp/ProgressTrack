"""Creating notifications, and who gets them.

`notify()` is the only writer. It is idempotent — one row per person per event
(a unique constraint) — so a Celery job that runs twice notifies once and
emails once.
"""

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.utils.timezone import now

from apps.core import policy
from apps.core.tasks import send_email

from .models import Notification


def notify(recipient, verb, target, *, message, link, actor=None, dedupe_key=""):
    """Record one notification and email it. Returns it, or None if it already
    existed or the recipient can't receive it (inactive, unverified, or the actor)."""
    if recipient is None or not (recipient.is_active and recipient.is_email_verified):
        return None
    if actor is not None and actor.pk == recipient.pk:
        return None  # nobody is told about their own action

    try:
        with transaction.atomic():
            notification = Notification.objects.create(
                recipient=recipient,
                actor=actor,
                verb=verb,
                target_type=ContentType.objects.get_for_model(target),
                target_id=str(target.pk),
                dedupe_key=dedupe_key,
                message=message[:255],
                link=link,
            )
    except IntegrityError:
        return None  # already told

    body = render_to_string(
        "notifications/email.txt",
        {"notification": notification, "url": f"{settings.SITE_URL}{link}"},
    )
    send_email.delay(f"ProgressTrack: {notification.message}", body, recipient.email)
    notification.emailed_at = now()
    notification.save(update_fields=["emailed_at"])
    return notification


def reviewers_for(update):
    """Who should be told an update is waiting: the project owner — or, when the
    owner wrote it (nobody reviews their own work), the first person up the
    owner's reporting line who may review it. One person, not a broadcast:
    a queue that pings five managers gets ignored by all five.
    """
    candidate = update.task.project.owner
    seen = set()
    while candidate is not None and candidate.pk not in seen:
        seen.add(candidate.pk)
        if policy.can_review_update(candidate, update):
            return [candidate]
        candidate = candidate.manager
    return []


def unread_count(user):
    if not user.is_authenticated:
        return 0
    return Notification.objects.for_user(user).unread().count()


def mark_read(queryset):
    return queryset.unread().update(read_at=now())
