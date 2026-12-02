"""Writing and submitting task updates (architecture.md §7, "Submitting a task update").

A draft is private and editable. Submitting is one-way: from then on the update
is history (hard rule 3) — corrections are new updates. So the checks below run
at submission, not while someone is still writing.

Submission rules, and where each lives:
  1. author actively assigned to the task ...... policy.can_create_update
  2. task not cancelled ......................... policy.can_create_update
  3. body has words once markup is stripped ..... UpdateForm (plain_text)
  4. progress >= last approved, unless flagged
     as a regression with a reason ............. UpdateForm
  5. <= MAX_SCREENSHOTS_PER_UPDATE ............... Phase 6 step 3 (uploads)
  6. 100% needs at least one screenshot ......... Phase 6 step 3 (uploads)
  7. per-task hourly rate limit ................. here, in the Redis cache
"""

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction

from apps.core.models import AuditAction, record_audit

from .models import TaskUpdate, UpdateStatus

RATE_WINDOW_SECONDS = 60 * 60


def _rate_key(task, author):
    return f"update-rate:{task.pk}:{author.pk}"


def submissions_left(task, author):
    used = cache.get(_rate_key(task, author)) or 0
    return max(0, settings.MAX_UPDATES_PER_TASK_PER_HOUR - used)


def _count_submission(task, author):
    key = _rate_key(task, author)
    cache.add(key, 0, timeout=RATE_WINDOW_SECONDS)
    try:
        cache.incr(key)
    except ValueError:  # expired between add() and incr()
        cache.set(key, 1, timeout=RATE_WINDOW_SECONDS)


def last_approved_progress(task):
    approved = task.last_approved_update()
    return approved.progress_percent if approved else 0


def open_draft(task, author):
    return TaskUpdate.objects.filter(task=task, author=author, status=UpdateStatus.DRAFT).first()


def timeline(viewer, task, limit=20):
    """Submitted updates on `task` that `viewer` may see, newest first, each with
    the change in progress since the one before it.

    Drafts are left out even for their author — theirs is shown separately as
    "your draft", since it is not yet part of the record.
    """
    rows = list(
        TaskUpdate.objects.visible_to(viewer)
        .filter(task=task)
        .exclude(status=UpdateStatus.DRAFT)
        .select_related("author", "review__reviewer")
        .order_by("-submitted_at", "-created_at")[: limit + 1]
    )
    from apps.core import policy

    entries = []
    for index, update in enumerate(rows[:limit]):
        update.task = task  # already loaded; spares the policy a query per row
        previous = rows[index + 1] if index + 1 < len(rows) else None
        entries.append(
            {
                "update": update,
                "delta": update.progress_percent - previous.progress_percent if previous else None,
                "can_review": policy.can_review_update(viewer, update),
            }
        )
    return entries


def save_draft(form, task, author):
    """Create or update the author's draft from a valid UpdateForm.

    Returns (update, created). Two tabs racing to create a first draft hit the
    one-draft constraint; the loser's text is merged into the winner's draft
    rather than lost.
    """
    update = form.save(commit=False)
    update.task = task
    update.author = author
    if task.has_subtasks:
        # Counted, never claimed (rule 3b): the update records where the
        # subtasks stood when it was written.
        update.progress_percent = task.progress_percent
    created = update._state.adding
    try:
        with transaction.atomic():
            update.save()
    except IntegrityError:
        existing = open_draft(task, author)
        for field in form.Meta.fields:
            setattr(existing, field, getattr(update, field))
        existing.save()
        return existing, False
    return update, created


@transaction.atomic
def submit(update, actor, request=None):
    """Draft → submitted. Callers have passed can_submit_update and the form."""
    update.mark_submitted()
    _count_submission(update.task, update.author)
    record_audit(
        AuditAction.UPDATE_SUBMITTED,
        actor=actor,
        target=update.task,
        request=request,
        update_id=str(update.pk),
        progress=update.progress_percent,
        hours=str(update.hours_spent),
        is_regression=update.is_regression,
    )
    from apps.notifications.services import queue_changed
    from apps.notifications.tasks import notify_reviewers

    transaction.on_commit(lambda: notify_reviewers.delay(str(update.pk)))
    transaction.on_commit(lambda: queue_changed(update))
    return update


def discard_draft(update, actor, request=None):
    update.delete()  # soft
    record_audit(
        AuditAction.UPDATE_DRAFT_DISCARDED,
        actor=actor,
        target=update.task,
        request=request,
        update_id=str(update.pk),
    )
