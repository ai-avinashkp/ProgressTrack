"""In-app notifications (architecture.md §5.5).

A notification is a row before it is anything else: the bell reads it, email
is sent from it (`emailed_at`), and Phase 8's live stream will publish it and
let a reconnecting browser catch up from it. Delivery can change without
touching the data.

It says *that* something happened and links to the page; it never carries the
content. Opening the link runs that page's own policy, so a notification about
work you have since been taken off leads to a 403, not to the work.
"""

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Q

from apps.core.models import UUIDModel


class Verb(models.TextChoices):
    UPDATE_SUBMITTED = "UPDATE_SUBMITTED", "Update to review"
    UPDATE_APPROVED = "UPDATE_APPROVED", "Update approved"
    CHANGES_REQUESTED = "CHANGES_REQUESTED", "Changes requested"
    TASK_ASSIGNED = "TASK_ASSIGNED", "Task assigned"
    TASK_OVERDUE = "TASK_OVERDUE", "Overdue"
    UPDATE_REMINDER = "UPDATE_REMINDER", "Update reminder"


class NotificationQuerySet(models.QuerySet):
    def for_user(self, user):
        """A user's own notifications. Nobody else's are ever visible — admins included."""
        if not user.is_authenticated:
            return self.none()
        return self.filter(recipient=user)

    def unread(self):
        return self.filter(read_at__isnull=True)


class Notification(UUIDModel):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    verb = models.CharField(max_length=32, choices=Verb.choices)

    # What it is about. object_id is text because every target has a UUID key.
    target_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    target_id = models.CharField(max_length=64)
    target = GenericForeignKey("target_type", "target_id")

    # Distinguishes repeats of the same kind of event about the same thing: the
    # due date an overdue alert was for, the day a reminder's quiet spell began.
    # Empty for one-off events. Part of the uniqueness, so a scheduled job that
    # runs hourly still notifies once per occurrence.
    dedupe_key = models.CharField(max_length=64, blank=True, default="")

    # Written by the server when the notification is created: a one-line
    # summary and an internal path (always reverse()d, never client input).
    message = models.CharField(max_length=255)
    link = models.CharField(max_length=255)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True)

    objects = NotificationQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # One notification per event per person: a redelivered job is a no-op.
            models.UniqueConstraint(
                fields=["recipient", "verb", "target_type", "target_id", "dedupe_key"],
                name="one_notification_per_event",
            ),
        ]
        indexes = [
            # The bell's unread count, on every page.
            models.Index(
                fields=["recipient"], condition=Q(read_at__isnull=True), name="notif_unread"
            ),
            # The paged list, newest first.
            models.Index(fields=["recipient", "-created_at"], name="notif_recipient_recent"),
        ]

    def __str__(self):
        return f"{self.get_verb_display()} for {self.recipient_id}: {self.message}"

    @property
    def is_unread(self):
        return self.read_at is None
