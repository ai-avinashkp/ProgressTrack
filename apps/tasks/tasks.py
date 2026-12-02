"""Background jobs for tasks and their evidence (hard rule 7: IDs in, idempotent)."""

import io
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from celery import shared_task
from django.conf import settings
from django.core.files.base import ContentFile
from django.db.models import Max, OuterRef, Subquery
from django.urls import reverse
from django.utils.timezone import now
from PIL import Image

from apps.notifications.models import Verb
from apps.notifications.services import notify

from .models import (
    CLOSED_STATUSES,
    Screenshot,
    Task,
    TaskAssignment,
    TaskStatus,
    TaskUpdate,
    UpdateStatus,
)

logger = logging.getLogger(__name__)

#: Longest side of a gallery thumbnail, in pixels. Twice the displayed size, for
#: high-density screens.
THUMBNAIL_SIZE = 480


def make_thumbnail(source):
    """WebP bytes of a downscaled copy. Only pixels are written — no metadata."""
    with Image.open(source) as image:
        image.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE))
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        out = io.BytesIO()
        image.save(out, format="WEBP", quality=80, method=4)
    return out.getvalue()


@shared_task(
    bind=True,
    autoretry_for=(OSError,),
    retry_backoff=True,
    max_retries=3,
    ignore_result=True,
)
def process_screenshot(self, screenshot_id):
    """Make the gallery thumbnail for one screenshot.

    The upload itself was already checked, cleaned, and stripped of EXIF in the
    request (tasks/screenshots.py) — that is a security step and never waits on
    a queue. This is only the slow, cosmetic part. Safe to repeat: a processed
    screenshot is left alone, and a removed one is simply gone.
    """
    shot = Screenshot.objects.filter(pk=screenshot_id).first()
    if shot is None:
        return "gone"
    if shot.is_processed and shot.thumbnail:
        return "already"

    with shot.image.open("rb") as handle:
        data = make_thumbnail(handle)

    if shot.thumbnail:
        shot.thumbnail.delete(save=False)
    shot.thumbnail.save(f"{shot.pk}.webp", ContentFile(data), save=False)
    shot.is_processed = True
    shot.save(update_fields=["thumbnail", "is_processed", "updated_at"])
    return "done"


# ---------------------------------------------------------------------------
# Scheduled (Celery beat — CELERY_BEAT_SCHEDULE in settings/base.py)
# ---------------------------------------------------------------------------


@shared_task(ignore_result=True)
def sweep_overdue_tasks():
    """Hourly. Tell the people holding an overdue task, and its project owner.

    Once per due date (dedupe_key): running every hour is harmless, and moving
    the due date gives a fresh alert when the new one passes too.
    """
    today = now().date()
    overdue = (
        Task.objects.filter(due_date__lt=today)
        .exclude(status__in=CLOSED_STATUSES)
        .select_related("project__owner")
        .prefetch_related("assignments__employee")
    )
    sent = 0
    for task in overdue:
        holders = [a.employee for a in task.assignments.all() if a.unassigned_at is None]
        recipients = {p.pk: p for p in [*holders, task.project.owner] if p is not None}
        for person in recipients.values():
            sent += bool(
                notify(
                    person,
                    Verb.TASK_OVERDUE,
                    task,
                    message=f"“{task.title}” is overdue (due {task.due_date:%d %b})",
                    link=reverse("tasks:detail", args=[task.pk]),
                    dedupe_key=task.due_date.isoformat(),
                )
            )
    return sent


@shared_task(ignore_result=True)
def stale_update_reminder():
    """Daily. Nudge whoever holds an in-progress task but has said nothing about
    it for STALE_UPDATE_DAYS — counting from their last submitted update on it,
    or from when they were given it.

    One reminder per quiet spell (dedupe_key = the day it began): posting an
    update ends the spell, and a later silence starts a new one.
    """
    cutoff = now() - timedelta(days=settings.STALE_UPDATE_DAYS)
    last_update = (
        TaskUpdate.objects.filter(task=OuterRef("task"), author=OuterRef("employee"))
        .exclude(status=UpdateStatus.DRAFT)
        .values("task")
        .annotate(last=Max("submitted_at"))
        .values("last")
    )
    assignments = (
        TaskAssignment.objects.active()
        .filter(task__status=TaskStatus.IN_PROGRESS, task__deleted_at__isnull=True)
        .annotate(last_update=Subquery(last_update))
        .select_related("task", "employee")
    )
    sent = 0
    for assignment in assignments:
        quiet_since = max(filter(None, [assignment.assigned_at, assignment.last_update]))
        if quiet_since > cutoff:
            continue
        days = (now() - quiet_since).days
        sent += bool(
            notify(
                assignment.employee,
                Verb.UPDATE_REMINDER,
                assignment.task,
                message=f"No update on “{assignment.task.title}” for {days} days",
                link=reverse("tasks:update_create", args=[assignment.task_id]),
                dedupe_key=quiet_since.date().isoformat(),
            )
        )
    return sent


#: Folders under MEDIA_ROOT that only screenshots write to. Nothing else is swept.
MEDIA_FOLDERS = ("screenshots", "thumbnails")


@shared_task(ignore_result=True)
def cleanup_orphan_media():
    """Weekly. Delete screenshot files no row points at.

    They appear when a task or project is hard-deleted (the rows cascade, the
    files don't) or an upload dies between writing the file and the row. Only
    files older than ORPHAN_MEDIA_GRACE_HOURS are touched, so an upload in
    flight is never mistaken for an orphan.
    """
    root = Path(settings.MEDIA_ROOT).resolve()
    referenced = set()
    for image, thumb in Screenshot.objects.values_list("image", "thumbnail"):
        referenced.update(name for name in (image, thumb) if name)

    cutoff = datetime.now(UTC) - timedelta(hours=settings.ORPHAN_MEDIA_GRACE_HOURS)
    removed = 0
    for folder in MEDIA_FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        for dirpath, _dirs, files in os.walk(base):
            for filename in files:
                path = Path(dirpath) / filename
                name = path.relative_to(root).as_posix()
                if name in referenced:
                    continue
                modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
                if modified > cutoff:
                    continue
                path.unlink(missing_ok=True)
                removed += 1
    if removed:
        logger.info("Removed %d orphaned media files", removed)
    return removed
