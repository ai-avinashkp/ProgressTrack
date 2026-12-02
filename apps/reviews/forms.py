from django import forms

from apps.core.widgets import MarkdownTextarea

from .models import ReviewDecision


class ReviewForm(forms.Form):
    """Approve, or send back with a comment.

    The decision is the button pressed (`decision=APPROVED` / `CHANGES_REQUESTED`),
    so there is no radio to forget. Who reviews and which update are never form
    fields — they come from the request and the policy-checked URL.
    """

    decision = forms.ChoiceField(choices=ReviewDecision.choices, widget=forms.HiddenInput)
    comment_md = forms.CharField(
        required=False,
        max_length=20_000,
        label="Comment",
        help_text="Markdown. Optional when approving; required when asking for changes — "
        "say what needs to change so they can act on it.",
        widget=MarkdownTextarea(attrs={"rows": 5}),
    )

    def clean(self):
        data = super().clean()
        if (
            data.get("decision") == ReviewDecision.CHANGES_REQUESTED
            and not (data.get("comment_md") or "").strip()
        ):
            self.add_error("comment_md", "Say what needs to change.")
        return data


AGE_CHOICES = [
    ("", "Any age"),
    ("1", "Waiting 1+ day"),
    ("3", "Waiting 3+ days"),
    ("7", "Waiting a week+"),
]


class QueueFilterForm(forms.Form):
    """Filter the review queue. Choices come from the viewer's own queue, so a
    filter can never name a project or person they could not already see."""

    q = forms.CharField(
        required=False, widget=forms.TextInput(attrs={"placeholder": "Search task or text"})
    )
    project = forms.ChoiceField(required=False)
    author = forms.ChoiceField(required=False, label="Employee")
    age = forms.TypedChoiceField(required=False, choices=AGE_CHOICES, coerce=int, empty_value=None)

    def __init__(self, *args, queue, **kwargs):
        """`queue` is the viewer's review-queue queryset. Two small distinct
        queries, not a walk over every update, however long the queue gets."""
        super().__init__(*args, **kwargs)
        projects = (
            queue.order_by()
            .values_list("task__project_id", "task__project__code", "task__project__name")
            .distinct()
        )
        authors = (
            queue.order_by()
            .values_list("author_id", "author__full_name", "author__email")
            .distinct()
        )
        self.fields["project"].choices = [
            ("", "Any project"),
            *sorted(
                ((str(pk), f"{code} {name}") for pk, code, name in projects), key=lambda kv: kv[1]
            ),
        ]
        self.fields["author"].choices = [
            ("", "Anyone"),
            *sorted(
                ((str(pk), name or email) for pk, name, email in authors), key=lambda kv: kv[1]
            ),
        ]
