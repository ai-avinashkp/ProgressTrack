"""Task forms — enforcement layer 2.

Rules 1-4 of §7's task checks are answered by `policy.can_assign_task`; rules
5-7 are quantitative and live here, where the manager can be told which limit
they hit and by how much.
"""

from django import forms
from django.core.exceptions import ValidationError

from apps.accounts.models import User
from apps.core import policy
from apps.projects.models import Milestone
from apps.projects.repos import validate_branch_name

from .models import (
    ESTIMATE_REQUIRED_PRIORITIES,
    STATUS_HELP,
    BlockReason,
    Priority,
    Subtask,
    SubtaskStatus,
    Task,
    TaskStatus,
)
from .services import (
    active_task_count,
    allowed_transitions_for,
    assignable_employees_for_task,
    needs_estimate,
    wip_limit,
)


class TaskForm(forms.ModelForm):
    """Create/edit a task.

    `status` is absent for the same reason it is absent from ProjectForm: moving
    work across the board is its own action, with its own transition rules.
    """

    class Meta:
        model = Task
        fields = [
            "title",
            "description_md",
            "milestone",
            "priority",
            "estimated_hours",
            "due_date",
        ]
        widgets = {
            "description_md": forms.Textarea(attrs={"rows": 5}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }
        help_texts = {
            "estimated_hours": "Required before a High or Urgent task can be assigned.",
        }

    def __init__(self, *args, project=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project or (self.instance.project if self.instance.pk else None)
        self.user = user

        # Milestones belong to one project; offering another project's would let
        # a task be filed under an unrelated checkpoint.
        self.fields["milestone"].queryset = Milestone.objects.filter(project=self.project)
        self.fields["milestone"].required = False

    def clean_due_date(self):
        due = self.cleaned_data.get("due_date")
        # Rule 4, restated where the user can act on it. Task.clean() enforces it
        # too, so a task created by any other path cannot slip past.
        if due and self.project and self.project.due_date and due > self.project.due_date:
            raise ValidationError(
                f"{self.project.code} is due {self.project.due_date:%d %b %Y}; "
                "a task cannot outlast its project."
            )
        return due

    def clean(self):
        cleaned = super().clean()
        priority = cleaned.get("priority")
        estimate = cleaned.get("estimated_hours")

        # Rule 7, as a warning at creation time rather than a surprise at
        # assignment time. Blocking here would stop a manager drafting the task
        # before they know how long it takes.
        if priority in ESTIMATE_REQUIRED_PRIORITIES and estimate is None:
            self.warn_missing_estimate = True

        return cleaned

    def save(self, commit=True):
        task = super().save(commit=False)
        if self.project and not task.project_id:
            task.project = self.project
        if not task.created_by_id:
            task.created_by = self.user
        if commit:
            task.save()
        return task


class TaskAssignmentForm(forms.Form):
    """Hand a task to someone. §7 task rules 1-7."""

    employee = forms.ModelChoiceField(
        queryset=User.objects.none(),
        help_text="Only members of this project. People with the least work in progress first.",
    )
    override_wip = forms.BooleanField(
        required=False,
        label="Assign anyway, over the work-in-progress limit",
    )
    override_reason = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Why is this acceptable?"}),
    )

    def __init__(self, *args, task=None, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.task = task
        self.actor = actor
        # Rules 2 and 5 as a queryset: non-members and current holders are not
        # offered, so the illegal option never renders.
        self.fields["employee"].queryset = assignable_employees_for_task(task)

    def clean(self):
        cleaned = super().clean()
        employee = cleaned.get("employee")

        # Rule 3 — a closed task takes no new owner. Checked before the target so
        # the blocking problem is reported, not the choice of person.
        if self.task.is_closed:
            raise ValidationError(
                f"This task is {self.task.get_status_display()}. Reopen it before assigning anyone."
            )

        # Rule 7 — high-priority work with no estimate cannot be planned around,
        # so it is blocked at the point it would be given to someone.
        if needs_estimate(self.task):
            raise ValidationError(
                f"{self.task.get_priority_display()} tasks need an estimate before "
                "they can be assigned. Edit the task and set one."
            )

        if employee is None:
            return cleaned

        # Rules 1, 2 (the membership invariant), 3 — one statement, two callers.
        if not policy.can_assign_task(self.actor, self.task, employee):
            raise ValidationError(
                f"{employee.full_name} cannot be assigned this task. "
                "They must be an active member of the project first."
            )

        # Rule 6 (already assigned) is not re-checked: the queryset excludes
        # current holders and is re-evaluated on submit, so ModelChoiceField
        # rejects them first. The genuine race hits the partial unique
        # constraint and is turned into a message by the view.

        # Rule 5 — WIP limit. A soft block: real work sometimes needs it, so the
        # override exists, but it demands a reason and is audited.
        active = active_task_count(employee)
        cap = wip_limit()

        if active >= cap and not cleaned.get("override_wip"):
            self.add_error(
                "employee",
                f"{employee.full_name} already has {active} task(s) in progress "
                f"(limit {cap}). Finish or reassign something, or tick the override.",
            )
        elif active >= cap and not (cleaned.get("override_reason") or "").strip():
            self.add_error("override_reason", "Give a reason for exceeding the limit.")

        return cleaned


class TaskStatusForm(forms.Form):
    """Move a task across the board.

    The choices are computed per user: an employee is never offered Done or
    Cancelled, so the control that would let them declare their own work
    finished does not exist.
    """

    status = forms.ChoiceField(choices=[])
    reason = forms.ChoiceField(
        required=False,
        label="Waiting on",
        choices=[("", "Choose what it's waiting on"), *BlockReason.choices],
        help_text="Only for “Waiting on something”.",
    )
    note = forms.CharField(
        required=False,
        max_length=300,
        label="What exactly is missing?",
        widget=forms.TextInput(attrs={"placeholder": "e.g. Payments API contract not delivered"}),
        help_text="Only for “Waiting on something”. Your manager sees this on the task.",
    )

    def __init__(self, *args, task=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.task = task
        self.user = user

        allowed = allowed_transitions_for(task, user)
        self.fields["status"].choices = [
            (status, TaskStatus(status).label) for status in TaskStatus if status in allowed
        ]
        #: For the template: what each offered status means.
        self.status_help = [
            (TaskStatus(status).label, STATUS_HELP[status])
            for status in TaskStatus
            if status in allowed
        ]
        if TaskStatus.BLOCKED not in allowed:
            # Nothing to explain if waiting is not an option from here.
            del self.fields["reason"]
            del self.fields["note"]

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("status") == TaskStatus.BLOCKED:
            # Required here, not on the fields: they only apply to one choice.
            if not cleaned.get("reason"):
                self.add_error("reason", "Say what kind of thing it's waiting on.")
            if not (cleaned.get("note") or "").strip():
                self.add_error("note", "Say what exactly is missing, so it can be chased.")
        return cleaned

    def clean_status(self):
        status = self.cleaned_data["status"]

        # Recomputed rather than trusted: the choices were built when the form
        # rendered, and both the task's status and the user's rights may have
        # changed since.
        if status not in allowed_transitions_for(self.task, self.user):
            raise ValidationError(
                f"A {self.task.get_status_display()} task cannot move to "
                f"{TaskStatus(status).label}."
            )
        return status


class ReopenTaskForm(forms.Form):
    reason = forms.CharField(
        widget=forms.TextInput(attrs={"placeholder": "Why is this being reopened?"}),
        help_text="Recorded in the audit log.",
    )


class SubtaskForm(forms.ModelForm):
    """The manager's half: what to do, and tips for doing it.

    `completion_md` is deliberately absent — the employee's account of the work
    is not the manager's to write, and a field that must not be set should not
    exist on the form at all.
    """

    class Meta:
        model = Subtask
        fields = ["title", "guidance_md", "order"]
        widgets = {
            "guidance_md": forms.Textarea(
                attrs={
                    "rows": 4,
                    "placeholder": "What needs doing, and any tips: files to touch, "
                    "gotchas, what 'done' looks like.",
                }
            ),
        }
        labels = {"guidance_md": "What to do / tips"}


class SubtaskCompletionForm(forms.ModelForm):
    """The employee's half: what I did, and how I did it."""

    mark_done = forms.BooleanField(
        required=False,
        initial=True,
        label="Mark this subtask done",
    )

    class Meta:
        model = Subtask
        fields = ["completion_md"]
        widgets = {
            "completion_md": forms.Textarea(
                attrs={
                    "rows": 6,
                    "autofocus": True,
                    "placeholder": "What you did, and how. Enough that someone "
                    "reading it in six months understands the change.",
                }
            ),
        }
        labels = {"completion_md": "What I did and how I did it"}

    def clean(self):
        cleaned = super().clean()
        explanation = (cleaned.get("completion_md") or "").strip()

        # The rule that makes the checkbox mean something. Marking work finished
        # with no account of it is a number, not evidence — the same principle as
        # "claiming 100% requires a screenshot", one level down.
        if cleaned.get("mark_done") and not explanation:
            self.add_error(
                "completion_md",
                "Say what you did and how before marking this done.",
            )

        return cleaned


class SubtaskStatusForm(forms.Form):
    """Re-status a subtask without going through the completion form."""

    status = forms.ChoiceField(choices=SubtaskStatus.choices)

    def __init__(self, *args, subtask=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.subtask = subtask

    def clean_status(self):
        status = self.cleaned_data["status"]

        # Same rule, enforced on this path too — otherwise it is a way around
        # the completion form.
        if status == SubtaskStatus.DONE and not self.subtask.is_documented:
            raise ValidationError("Write what you did before marking this done.")
        return status


class TaskBranchForm(forms.ModelForm):
    """Which branch this task's work happens on."""

    class Meta:
        model = Task
        fields = ["branch_name"]
        widgets = {"branch_name": forms.TextInput(attrs={"placeholder": "feat/login-flow"})}
        labels = {"branch_name": "Branch"}

    def clean_branch_name(self):
        # Validated against git's ref rules before it is interpolated into a URL
        # path (architecture.md §5.7).
        return validate_branch_name(self.cleaned_data["branch_name"].strip())


class TaskFilterForm(forms.Form):
    """Filter for the task board."""

    q = forms.CharField(
        required=False, widget=forms.TextInput(attrs={"placeholder": "Search title"})
    )
    status = forms.ChoiceField(required=False, choices=[("", "Any status"), *TaskStatus.choices])
    priority = forms.ChoiceField(required=False, choices=[("", "Any priority"), *Priority.choices])
    show_closed = forms.BooleanField(required=False, label="Include done and cancelled")
    overdue = forms.BooleanField(required=False, label="Overdue only")
