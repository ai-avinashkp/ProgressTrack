"""Project and assignment forms — enforcement layer 2.

The forms narrow their own querysets so illegal options never render, and
re-check the policy on submit. Neither replaces the view's check: a form is
only reached after `@policy_required` has already said yes.
"""

from django import forms
from django.core.exceptions import ValidationError
from django.utils.timezone import now

from apps.accounts.models import User
from apps.core import policy

from .models import ASSIGNABLE_STATUSES, Milestone, Project, ProjectRepository, ProjectRole
from .repos import validate_branch_name, validate_repo_url
from .services import (
    MAX_ALLOCATION_PERCENT,
    assignable_employees,
    current_allocation,
    eligible_owners,
)


class ProjectForm(forms.ModelForm):
    """Create/edit a project.

    `owner` is added conditionally rather than always-present-and-disabled: a
    manager has no business seeing a dropdown of other managers to hand work to.

    `status` is deliberately absent. A project starts as DRAFT and changes state
    through `ProjectStatusForm`, which can warn about the consequences — burying
    a status change inside a general edit form makes it too easy to close a
    project by accident while renaming it.
    """

    class Meta:
        model = Project
        fields = ["code", "name", "description_md", "start_date", "due_date"]
        widgets = {
            "description_md": forms.Textarea(attrs={"rows": 6}),
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "code": forms.TextInput(attrs={"placeholder": "EPP-2026-014"}),
        }
        help_texts = {
            "description_md": "Markdown. Rendered safely when Phase 6 lands the sanitizer.",
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        # Not `instance.pk`: UUID primary keys are assigned at construction, so
        # an unsaved project already has one. _state.adding is what says "new".
        self.is_new = self.instance._state.adding
        #: The owner before this edit, so the view can confirm a hand-over.
        self.original_owner = None if self.is_new else self.instance.owner

        if policy.can_set_project_owner(user):
            # Administrators and directors may make someone else accountable —
            # a director only within their own line (eligible_owners).
            self.fields["owner"] = forms.ModelChoiceField(
                queryset=eligible_owners(user),
                initial=user.pk if self.is_new else self.instance.owner_id,
                help_text="The person accountable for this project.",
            )

    def clean_owner(self):
        owner = self.cleaned_data["owner"]
        project = None if self.is_new else self.instance
        if not policy.can_set_project_owner(self.user, owner, project=project):
            raise ValidationError("You cannot make this person the owner of this project.")
        return owner

    @property
    def owner_changing(self):
        new = self.cleaned_data.get("owner") if hasattr(self, "cleaned_data") else None
        return bool(self.original_owner and new and new.pk != self.original_owner.pk)

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        clash = Project.all_objects.filter(code__iexact=code)
        if self.instance.pk:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            # all_objects on purpose: a soft-deleted project still holds its code,
            # and reusing it would make two different projects share an identity
            # in the audit trail.
            raise ValidationError("A project already uses this code.")
        return code

    def save(self, commit=True):
        project = super().save(commit=False)

        # On edit, a change of owner goes through services.change_owner so it
        # is audited; the view does that after confirmation. Here only a new
        # project takes its owner from the form.
        if not project.owner_id:
            project.owner = self.cleaned_data.get("owner") or self.user

        if not project.created_by_id:
            project.created_by = self.user

        if commit:
            project.save()
        return project


class ProjectAssignmentForm(forms.Form):
    """Put an employee on a project. §7 project rules 1-7.

    Rules 1-4 are re-asserted through `policy.can_assign_project` rather than
    reimplemented — one statement of a rule, checked from two places.
    Rules 5-7 are quantitative and live here, where the manager can be told
    which limit they hit.
    """

    employee = forms.ModelChoiceField(
        queryset=User.objects.none(),
        help_text="Employees with no current project are listed first.",
    )
    role_on_project = forms.ChoiceField(
        choices=ProjectRole.choices, initial=ProjectRole.CONTRIBUTOR
    )
    allocation_percent = forms.IntegerField(
        min_value=1,
        max_value=100,
        initial=100,
        help_text="Share of this person's capacity on this project.",
    )
    override_allocation = forms.BooleanField(
        required=False,
        label="Assign anyway, over capacity",
        help_text="Only tick this if you have accepted the over-allocation.",
    )
    override_reason = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Why is this acceptable?"}),
    )

    def __init__(self, *args, project=None, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        self.actor = actor
        # Layer 2: the dropdown physically cannot offer someone who is already
        # on the team, deactivated, unverified, or not someone this actor may add.
        self.fields["employee"].queryset = assignable_employees(project, actor)

    def clean(self):
        cleaned = super().clean()
        employee = cleaned.get("employee")

        # Rule 7 — a project already past its due date should not take on people.
        # Checked before the target so the manager sees the blocking problem
        # rather than a complaint about their choice of employee.
        if self.project.due_date and self.project.due_date < now().date():
            raise ValidationError(
                f"{self.project.code} was due on {self.project.due_date:%d %b %Y}. "
                "Move the due date before adding anyone."
            )

        # Rule 2 — restated here because the form can be rendered, then the
        # project put on hold in another tab before submit.
        if self.project.status not in ASSIGNABLE_STATUSES:
            raise ValidationError(
                f"{self.project.get_status_display()} projects do not take new assignments."
            )

        if employee is None:
            return cleaned

        # Rules 1, 3, 4 — the authorization question, asked once, in one place.
        if not policy.can_assign_project(self.actor, self.project, employee):
            raise ValidationError("You are not allowed to assign this person to this project.")

        # Rule 5 (already assigned) is not re-checked here on purpose. The field's
        # queryset excludes current members and is re-evaluated on every submit,
        # so ModelChoiceField rejects them as an invalid choice before this runs —
        # a check here would be unreachable code claiming to guard something. The
        # genuine race (two managers submitting at once) is caught by the partial
        # unique constraint and turned into a message by the view.

        # Rule 6 — allocation ceiling.
        requested = cleaned.get("allocation_percent") or 0
        existing = current_allocation(employee)
        total = existing + requested

        if total > MAX_ALLOCATION_PERCENT and not cleaned.get("override_allocation"):
            self.add_error(
                "allocation_percent",
                f"{employee.full_name} is already allocated {existing}%. "
                f"Adding {requested}% takes them to {total}%. "
                "Reduce the allocation, or tick the override and say why.",
            )
        elif total > MAX_ALLOCATION_PERCENT and not (cleaned.get("override_reason") or "").strip():
            # An override with no reason is indistinguishable from a mis-click,
            # and the audit entry it produces would be worthless.
            self.add_error("override_reason", "Give a reason for the over-allocation.")

        cleaned["allocation_total_after"] = total
        return cleaned


class MilestoneForm(forms.ModelForm):
    class Meta:
        model = Milestone
        fields = ["name", "due_date", "order"]
        widgets = {"due_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = Milestone.objects.filter(project=self.project, name__iexact=name)
        if self.instance.pk:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise ValidationError("This project already has a milestone with that name.")
        return name

    def clean_due_date(self):
        due = self.cleaned_data.get("due_date")
        if due and self.project.due_date and due > self.project.due_date:
            raise ValidationError(
                f"Cannot fall after the project's own due date ({self.project.due_date:%d %b %Y})."
            )
        return due


class ProjectRepositoryForm(forms.ModelForm):
    """Link a project to where its code lives.

    The URL ends up in an `href`, so validation here is security code: see
    apps/projects/repos.py and architecture.md §5.7.
    """

    # Declared explicitly for `assume_scheme`: the ModelForm default is Django's
    # deprecated "http", and a bare "github.com/acme/portal" would then be
    # normalised to http:// and rejected by validate_repo_url as insecure.
    url = forms.URLField(
        assume_scheme="https",
        max_length=300,
        widget=forms.URLInput(attrs={"placeholder": "https://github.com/acme/portal"}),
    )

    class Meta:
        model = ProjectRepository
        fields = ["provider", "url", "default_branch", "is_primary"]
        widgets = {
            "default_branch": forms.TextInput(attrs={"placeholder": "main"}),
        }
        help_texts = {
            "is_primary": "Tasks build their branch links against the primary repository.",
        }

    def __init__(self, *args, project=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        self.user = user

    def clean(self):
        cleaned = super().clean()
        url, provider = cleaned.get("url"), cleaned.get("provider")

        if url and provider:
            try:
                # Scheme and host, not just URLField's shape check. Without the
                # scheme rule a javascript: URL stored here is stored XSS as soon
                # as a template renders it as a link.
                cleaned["url"] = validate_repo_url(url, provider)
            except ValidationError as exc:
                self.add_error("url", exc)

        if branch := cleaned.get("default_branch"):
            try:
                validate_branch_name(branch)
            except ValidationError as exc:
                self.add_error("default_branch", exc)

        if cleaned.get("url"):
            clash = ProjectRepository.objects.filter(
                project=self.project, url=cleaned["url"]
            ).exclude(pk=self.instance.pk)
            if clash.exists():
                self.add_error("url", "This repository is already linked to the project.")

        return cleaned

    def save(self, commit=True):
        repo = super().save(commit=False)
        repo.project = self.project
        if not repo.created_by_id:
            repo.created_by = self.user or self.project.owner
        if commit:
            repo.save()
            if repo.is_primary:
                # Exactly one primary: tasks resolve their branch links through
                # it, and two candidates would make that resolution arbitrary.
                ProjectRepository.objects.filter(project=self.project).exclude(pk=repo.pk).update(
                    is_primary=False
                )
        return repo


class ProjectStatusForm(forms.Form):
    """Status changes are their own action, not a side effect of editing."""

    status = forms.ChoiceField(choices=Project._meta.get_field("status").choices)

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        self.fields["status"].initial = project.status

    def clean_status(self):
        status = self.cleaned_data["status"]

        if status == self.project.status:
            raise ValidationError(f"The project is already {self.project.get_status_display()}.")

        if status not in ASSIGNABLE_STATUSES and self.project.active_assignments().exists():
            # Not a hard block: work legitimately gets paused or finished with a
            # team still attached. Say what it will do so it is not a surprise.
            self.add_error(
                "status",
                "This project still has people assigned — they will keep access but "
                "no one new can be added. Remove them first if that is not what you want.",
            )

        return status


class AssignmentSearchForm(forms.Form):
    """Filter for the project list."""

    q = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Search code or name"}),
    )
    status = forms.ChoiceField(
        required=False,
        choices=[("", "Any status"), *Project._meta.get_field("status").choices],
    )
