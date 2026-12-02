"""Reviewing a submitted update (architecture.md §7, "Reviewing an update").

One decision per update, by someone who manages the project and is not the
author (policy.can_review_update). The decision is final: disagreement is
answered by the employee posting a new update, never by re-reviewing.

The review touches exactly one field of the update — `status` — and nothing the
employee wrote. That is the review workflow the status field exists for, not an
edit: hard rule 3 protects the content, which stays frozen.

Approval moves the task's progress through Task.recalculate_progress() (rule
3b): for a task without subtasks that adopts the newest approved figure; with
subtasks, progress stays counted. A task that reaches 100% goes to "Ready for
review"; marking it Done remains the manager's separate, deliberate action.
"""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils.timezone import now

from apps.core.models import AuditAction, record_audit
from apps.core.queue import enqueue
from apps.tasks.models import CLOSED_STATUSES, TaskStatus, TaskUpdate, UpdateStatus
from apps.tasks.services import change_status

from .models import ReviewDecision, UpdateReview


class AlreadyReviewed(Exception):
    """Someone else decided this update first (two reviewers, one update)."""


def review_queue(viewer):
    """Submitted updates this viewer may review: never their own, oldest first.

    visible_to() already limits a manager to their projects and a director to
    their line; excluding the viewer's own updates matches can_review_update.
    """
    return (
        TaskUpdate.objects.visible_to(viewer)
        .pending_review()
        .exclude(author=viewer)
        .select_related("author", "task__project")
        .order_by("submitted_at", "created_at")
    )


def filter_queue(queue, *, project=None, author=None, older_than_days=None, q=""):
    if project:
        queue = queue.filter(task__project_id=project)
    if author:
        queue = queue.filter(author_id=author)
    if older_than_days:
        queue = queue.filter(submitted_at__lte=now() - timedelta(days=older_than_days))
    if q:
        queue = queue.filter(Q(task__title__icontains=q) | Q(body_md__icontains=q))
    return queue


def sent_back(user):
    """The user's updates that came back with changes requested and that they
    have not yet answered with a newer submitted update on the same task.

    Answered ones drop out, so the dashboard count means "still to do".
    """
    answered = TaskUpdate.objects.filter(
        task=OuterRef("task"),
        author=user,
        submitted_at__gt=OuterRef("submitted_at"),
    ).exclude(status=UpdateStatus.DRAFT)
    return (
        TaskUpdate.objects.visible_to(user)
        .filter(author=user, status=UpdateStatus.CHANGES_REQUESTED)
        .exclude(Exists(answered))
        .select_related("task__project", "review__reviewer")
        .order_by("-submitted_at")
    )


@transaction.atomic
def decide(update, reviewer, decision, comment_md="", request=None):
    """Record the decision and apply its effects. Raises AlreadyReviewed on a race."""
    # Re-read inside the transaction: the page may be stale.
    fresh = TaskUpdate.objects.select_related("task").get(pk=update.pk)
    if fresh.status != UpdateStatus.SUBMITTED:
        raise AlreadyReviewed

    try:
        with transaction.atomic():
            review = UpdateReview.objects.create(
                update=fresh, reviewer=reviewer, decision=decision, comment_md=comment_md
            )
    except IntegrityError as exc:  # the OneToOne: someone got there first
        raise AlreadyReviewed from exc

    fresh.status = (
        UpdateStatus.APPROVED
        if decision == ReviewDecision.APPROVED
        else UpdateStatus.CHANGES_REQUESTED
    )
    fresh.save(update_fields=["status", "updated_at"])

    task = fresh.task
    before = task.progress_percent
    moved_to_review = False
    if decision == ReviewDecision.APPROVED:
        task.recalculate_progress()
        if task.progress_percent == 100 and task.status not in CLOSED_STATUSES | {
            TaskStatus.IN_REVIEW
        }:
            change_status(task, TaskStatus.IN_REVIEW, actor=reviewer, request=request)
            moved_to_review = True

    record_audit(
        AuditAction.UPDATE_REVIEWED,
        actor=reviewer,
        target=task,
        request=request,
        update_id=str(fresh.pk),
        decision=decision,
        author=str(fresh.author),
        progress_before=before,
        progress_after=task.progress_percent,
    )
    from apps.notifications.services import queue_changed
    from apps.notifications.tasks import notify_author

    transaction.on_commit(lambda: enqueue(notify_author, str(review.pk)))
    transaction.on_commit(lambda: queue_changed(fresh))
    return review, moved_to_review
