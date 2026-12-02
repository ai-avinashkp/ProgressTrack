"""Abstract base models shared by every app.

Nothing here is concrete — these exist so that UUID primary keys, timestamps, and
soft deletion are decided once rather than per-model.
"""

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class UUIDModel(models.Model):
    """UUID primary key.

    IDs appear in URLs (/tasks/<uuid>/). Sequential integers would leak how much
    work the organization has and invite enumeration of objects the requester
    cannot see. This is defense-in-depth, never a substitute for a policy check.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class MarkdownFieldsMixin(models.Model):
    """Keep each `<name>_html` column in step with its `<name>_md` source.

    Rendered on save, through apps/core/markdown.py, so no code path — view,
    admin, seed, shell — can store Markdown without its sanitized HTML, and no
    template ever needs to render Markdown itself. Saves that pass
    `update_fields` re-render only the sources they touch.

        class Task(MarkdownFieldsMixin, ...):
            MARKDOWN_FIELDS = [("description_md", "description_html")]
    """

    MARKDOWN_FIELDS = ()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        touched = self.render_markdown_fields(only=update_fields)
        if update_fields is not None and touched:
            kwargs["update_fields"] = {*update_fields, *touched}
        super().save(*args, **kwargs)

    def render_markdown_fields(self, only=None):
        from .markdown import render_markdown

        touched = []
        for source, target in self.MARKDOWN_FIELDS:
            if only is None or source in only:
                setattr(self, target, render_markdown(getattr(self, source)))
                touched.append(target)
        return touched


class SoftDeleteQuerySet(models.QuerySet):
    def delete(self):
        """Soft-delete the whole queryset.

        Overriding this matters: without it, `.filter(...).delete()` bypasses
        Model.delete() and hard-deletes rows.
        """
        return self.update(deleted_at=timezone.now())

    def hard_delete(self):
        return super().delete()

    def alive(self):
        return self.filter(deleted_at__isnull=True)

    def dead(self):
        return self.filter(deleted_at__isnull=False)


class SoftDeleteManager(models.Manager.from_queryset(SoftDeleteQuerySet)):
    """Default manager — hides soft-deleted rows."""

    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class SoftDeleteModel(models.Model):
    """Deletion marks a row rather than removing it.

    A progress log whose history can be erased is not an audit trail. `objects`
    hides deleted rows; `all_objects` sees everything, for admin and recovery.
    """

    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    # Order matters: the first manager becomes _default_manager, which is what
    # related-object access and dumpdata use.
    objects = SoftDeleteManager()
    all_objects = models.Manager.from_queryset(SoftDeleteQuerySet)()

    class Meta:
        abstract = True

    @property
    def is_deleted(self):
        return self.deleted_at is not None

    def delete(self, using=None, keep_parents=False):
        self.deleted_at = timezone.now()
        self.save(using=using, update_fields=["deleted_at"])

    def restore(self):
        self.deleted_at = None
        self.save(update_fields=["deleted_at"])

    def hard_delete(self, using=None, keep_parents=False):
        super().delete(using=using, keep_parents=keep_parents)


class AuditAction(models.TextChoices):
    USER_CREATED = "USER_CREATED", "User created"
    INVITE_SENT = "INVITE_SENT", "Invitation sent"
    USER_UPDATED = "USER_UPDATED", "User details changed"
    ROLE_CHANGED = "ROLE_CHANGED", "Role changed"
    REPORTING_LINE_CHANGED = "REPORTING_LINE_CHANGED", "Reporting line changed"
    USER_DEACTIVATED = "USER_DEACTIVATED", "User deactivated"
    USER_REACTIVATED = "USER_REACTIVATED", "User reactivated"
    PROJECT_ASSIGNED = "PROJECT_ASSIGNED", "Employee assigned to project"
    PROJECT_UNASSIGNED = "PROJECT_UNASSIGNED", "Employee removed from project"
    PROJECT_STATUS_CHANGED = "PROJECT_STATUS_CHANGED", "Project status changed"
    PROJECT_OWNER_CHANGED = "PROJECT_OWNER_CHANGED", "Project handed to a new owner"
    PROJECT_DELETED = "PROJECT_DELETED", "Project deleted"
    PROJECT_RESTORED = "PROJECT_RESTORED", "Project restored"
    REPOSITORY_UNLINKED = "REPOSITORY_UNLINKED", "Repository unlinked"
    TASK_DELETED = "TASK_DELETED", "Task deleted"
    TASK_RESTORED = "TASK_RESTORED", "Task restored"
    SUBTASK_DELETED = "SUBTASK_DELETED", "Subtask removed"
    TASK_ASSIGNED = "TASK_ASSIGNED", "Task assigned"
    TASK_UNASSIGNED = "TASK_UNASSIGNED", "Task unassigned"
    TASK_STATUS_CHANGED = "TASK_STATUS_CHANGED", "Task status changed"
    TASK_REOPENED = "TASK_REOPENED", "Task reopened"
    SUBTASK_COMPLETED = "SUBTASK_COMPLETED", "Subtask completed"
    SUBTASK_REOPENED = "SUBTASK_REOPENED", "Subtask reopened"
    SUBTASK_UPDATED = "SUBTASK_UPDATED", "Subtask notes updated"
    UPDATE_SUBMITTED = "UPDATE_SUBMITTED", "Update submitted"
    SCREENSHOT_ATTACHED = "SCREENSHOT_ATTACHED", "Screenshot attached"
    SCREENSHOT_REMOVED = "SCREENSHOT_REMOVED", "Screenshot removed"
    UPDATE_DRAFT_DISCARDED = "UPDATE_DRAFT_DISCARDED", "Draft update discarded"
    UPDATE_REVIEWED = "UPDATE_REVIEWED", "Update reviewed"
    UPDATES_EXPORTED = "UPDATES_EXPORTED", "Updates exported to CSV"
    LIMIT_OVERRIDDEN = "LIMIT_OVERRIDDEN", "Assignment limit overridden"
    PERMISSION_DENIED = "PERMISSION_DENIED", "Permission denied"
    LOGIN_LOCKED = "LOGIN_LOCKED", "Sign-in locked after repeated failures"
    LOGIN_UNLOCKED = "LOGIN_UNLOCKED", "Sign-in lock cleared"
    IMPERSONATION = "IMPERSONATION", "User impersonated"


class AuditEvent(UUIDModel):
    """Append-only record of consequential actions.

    Deliberately not a SoftDeleteModel and deliberately without update/delete
    helpers: the value of an audit trail is that it cannot be tidied up. The
    admin registration is read-only for the same reason.

    The target is stored denormalized (type name + id + label) rather than as a
    GenericForeignKey, so an event survives the deletion of whatever it
    describes. A trail full of dangling references is worse than none.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_events",
        help_text="Null once the acting user is deleted; the label below survives.",
    )
    actor_label = models.CharField(max_length=255, blank=True)

    action = models.CharField(max_length=32, choices=AuditAction.choices, db_index=True)

    target_type = models.CharField(max_length=64, blank=True, db_index=True)
    target_id = models.CharField(max_length=64, blank=True, db_index=True)
    target_label = models.CharField(max_length=255, blank=True)

    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["target_type", "target_id"])]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action} by {self.actor_label or 'system'}"


def record_audit(action, actor=None, target=None, request=None, **metadata):
    """Write an audit event. Never raises into the caller's flow.

    Auditing is observability, not business logic: a failure to record must not
    roll back the action that was being recorded.
    """
    import logging

    fields = {
        "action": action,
        "actor": actor if getattr(actor, "pk", None) else None,
        "actor_label": str(actor) if actor else "",
        "metadata": metadata or {},
    }

    if target is not None:
        fields["target_type"] = type(target).__name__
        fields["target_id"] = str(getattr(target, "pk", ""))
        fields["target_label"] = str(target)[:255]

    if request is not None:
        fields["ip_address"] = request.META.get("REMOTE_ADDR")
        fields["user_agent"] = request.META.get("HTTP_USER_AGENT", "")[:255]

    try:
        return AuditEvent.objects.create(**fields)
    except Exception:
        logging.getLogger("security").exception("Failed to record audit event %s", action)
        return None
