"""Notification jobs (architecture.md §9). IDs in; each is safe to run twice.

Queued with transaction.on_commit by the action that triggers them, so the
worker always finds the row. Each re-reads current state: if the update was
withdrawn or the assignment ended before the job ran, nobody is told.
"""

from celery import shared_task
from django.urls import reverse

from apps.reviews.models import ReviewDecision, UpdateReview
from apps.tasks.models import TaskAssignment, TaskUpdate, UpdateStatus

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
