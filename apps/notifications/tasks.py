"""Notification jobs (architecture.md §9). IDs in; each is safe to run twice.

Queued with transaction.on_commit by the action that triggers them, so the
worker always finds the row. Each re-reads current state: if the update was
withdrawn or the assignment ended before the job ran, nobody is told.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from celery import shared_task
from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.timezone import now

from apps.accounts.models import Role, User
from apps.core import policy
from apps.core.queue import enqueue
from apps.core.safecache import cache
from apps.core.tasks import send_email
from apps.projects.models import Project
from apps.reviews.models import ReviewDecision, UpdateReview
from apps.reviews.services import review_queue
from apps.tasks.models import CLOSED_STATUSES, Task, TaskAssignment, TaskUpdate, UpdateStatus

from .models import Verb
from .services import notify, reviewers_for

RETRY = {
    "bind": True,
    "autoretry_for": (ConnectionError, TimeoutError),
    "retry_backoff": True,
    "max_retries": 5,
    "ignore_result": True,
}


@shared_task(**RETRY)
def notify_reviewers(self, update_id):
    update = (
        TaskUpdate.objects.select_related("task__project__owner", "author")
        .filter(pk=update_id, status=UpdateStatus.SUBMITTED)
        .first()
    )
    if update is None:
        return 0  # reviewed already, or gone
    sent = 0
    for reviewer in reviewers_for(update):
        sent += bool(
            notify(
                reviewer,
                Verb.UPDATE_SUBMITTED,
                update,
                actor=update.author,
                message=f"{update.author.full_name} submitted an update on “{update.task.title}”",
                link=reverse("reviews:detail", args=[update.pk]),
            )
        )
    return sent


@shared_task(**RETRY)
def notify_author(self, review_id):
    review = (
        UpdateReview.objects.select_related("update__author", "update__task", "reviewer")
        .filter(pk=review_id)
        .first()
    )
    if review is None:
        return 0
    update = review.update
    approved = review.decision == ReviewDecision.APPROVED
    title = update.task.title
    return int(
        bool(
            notify(
                update.author,
                Verb.UPDATE_APPROVED if approved else Verb.CHANGES_REQUESTED,
                update,
                actor=review.reviewer,
                message=(
                    f"Your update on “{title}” was approved"
                    if approved
                    else f"Changes requested on your update on “{title}”"
                ),
                link=reverse("tasks:detail", args=[update.task_id]),
            )
        )
    )


@shared_task(**RETRY)
def notify_assignee(self, assignment_id):
    assignment = (
        TaskAssignment.objects.select_related("task", "employee", "assigned_by")
        .filter(pk=assignment_id, unassigned_at__isnull=True)
        .first()
    )
    if assignment is None:
        return 0
    return int(
        bool(
            notify(
                assignment.employee,
                Verb.TASK_ASSIGNED,
                assignment,
                actor=assignment.assigned_by,
                message=f"You were given “{assignment.task.title}”",
                link=reverse("tasks:detail", args=[assignment.task_id]),
            )
        )
    )


# ---------------------------------------------------------------------------
# Scheduled (Celery beat)
# ---------------------------------------------------------------------------


def _digest_for(user, local_now):
    """What a manager missed yesterday, in their own timezone. None if nothing."""
    tz = local_now.tzinfo
    start = datetime.combine(local_now.date() - timedelta(days=1), time.min, tzinfo=tz)
    end = start + timedelta(days=1)
    queue = review_queue(user)
    submitted = list(
        queue.filter(submitted_at__gte=start, submitted_at__lt=end).select_related("author", "task")
    )
    waiting = queue.count()
    overdue = (
        Task.objects.visible_to(user)
        .filter(project__in=_managed_projects(user), due_date__lt=local_now.date())
        .exclude(status__in=CLOSED_STATUSES)
        .count()
    )
    if not (submitted or waiting or overdue):
        return None
    return {
        "user": user,
        "day": start.date(),
        "submitted": submitted,
        "waiting": waiting,
        "overdue": overdue,
        "queue_url": f"{settings.SITE_URL}{reverse('reviews:queue')}",
    }


def _managed_projects(user):
    return [p.pk for p in Project.objects.visible_to(user) if policy.manages_project(user, p)]


@shared_task(ignore_result=True)
def daily_digest():
    """Hourly; emails each manager and director at DIGEST_HOUR in *their* timezone.

    Running every hour and choosing by local time is what makes "08:00" mean
    08:00 for everyone. Once per person per local day (cache-held marker), and
    nothing is sent on a day with nothing to say.
    """
    sent = 0
    people = User.objects.filter(
        role__in=[Role.MANAGER, Role.DIRECTOR], is_active=True, email_verified_at__isnull=False
    )
    for user in people:
        try:
            local_now = now().astimezone(ZoneInfo(user.timezone))
        except (ZoneInfoNotFoundError, ValueError):
            local_now = now()
        if local_now.hour != settings.DIGEST_HOUR:
            continue
        marker = f"digest:{user.pk}:{local_now.date().isoformat()}"
        if cache.add(marker, 1, 2 * 24 * 60 * 60) is False:  # None (no cache) still sends
            continue
        context = _digest_for(user, local_now)
        if context is None:
            continue
        body = render_to_string("notifications/digest.txt", context)
        enqueue(
            send_email,
            f"ProgressTrack: your summary for {context['day']:%a %d %b}",
            body,
            user.email,
        )
        sent += 1
    return sent
