"""Manager review of a submitted task update."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.timezone import now

from apps.core.models import MarkdownFieldsMixin, TimeStampedModel, UUIDModel
from apps.tasks.models import TaskUpdate


class ReviewDecision(models.TextChoices):
    APPROVED = "APPROVED", "Approved"
    CHANGES_REQUESTED = "CHANGES_REQUESTED", "Changes requested"


class UpdateReview(MarkdownFieldsMixin, UUIDModel, TimeStampedModel):
    """One decision per update.

    OneToOne rather than ForeignKey: an update is reviewed once. Disagreement
    with a decision is resolved by the employee posting a new update, not by
    re-reviewing the old one.
    """

    update = models.OneToOneField(TaskUpdate, on_delete=models.CASCADE, related_name="review")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="reviews_given"
    )
    decision = models.CharField(max_length=20, choices=ReviewDecision.choices)
    MARKDOWN_FIELDS = [("comment_md", "comment_html")]

    comment_md = models.TextField(blank=True)
    comment_html = models.TextField(blank=True, editable=False)
    reviewed_at = models.DateTimeField(default=now)

    class Meta:
        ordering = ["-reviewed_at"]

    def __str__(self):
        return f"{self.get_decision_display()} by {self.reviewer}"

    def clean(self):
        super().clean()

        # Nobody signs off their own work — including managers, who can both
        # author updates and review them.
        if self.reviewer_id and self.update_id and self.reviewer_id == self.update.author_id:
            raise ValidationError({"reviewer": "You cannot review your own update."})

        # An employee cannot act on a blank rejection.
        if self.decision == ReviewDecision.CHANGES_REQUESTED and not self.comment_md.strip():
            raise ValidationError({"comment_md": "Say what needs to change."})

    @property
    def is_approval(self):
        return self.decision == ReviewDecision.APPROVED
