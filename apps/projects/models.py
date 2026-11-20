"""Projects, teams, and milestones.

ProjectAssignment is the join table that grants an employee any visibility at
all — see references/architecture.md §6.1. Nothing else does.
"""

from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.timezone import now

from apps.accounts.models import Role
from apps.core.models import (
    MarkdownFieldsMixin,
    SoftDeleteModel,
    SoftDeleteQuerySet,
    TimeStampedModel,
    UUIDModel,
)

from .repos import (
    RepoProvider,
    branch_url,
    compare_url,
    pull_request_url,
    validate_branch_name,
    validate_repo_url,
)


class ProjectStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    ACTIVE = "ACTIVE", "Active"
    ON_HOLD = "ON_HOLD", "On hold"
    COMPLETED = "COMPLETED", "Completed"
    ARCHIVED = "ARCHIVED", "Archived"


#: Employees may only be added to a project in one of these states (§7, rule 2).
ASSIGNABLE_STATUSES = {ProjectStatus.DRAFT, ProjectStatus.ACTIVE}


class ProjectRole(models.TextChoices):
    CONTRIBUTOR = "CONTRIBUTOR", "Contributor"
    LEAD = "LEAD", "Lead"
    REVIEWER = "REVIEWER", "Reviewer"


class ProjectQuerySet(SoftDeleteQuerySet):
    def visible_to(self, user):
        """Narrow to the projects `user` may see.

        This is the enforcement point for zero default access: for an employee
        with no assignment the result is empty *by construction*, not because
        something was filtered out afterwards.
        """
        if not user.is_authenticated:
            return self.none()

        if user.is_superuser or user.has_perm("projects.view_all_projects"):
            return self

        if user.role == Role.DIRECTOR:
            # Everything owned anywhere down their reporting line, plus their own.
            scope = {user.pk, *user.reporting_chain_ids()}
            return self.filter(
                Q(owner_id__in=scope)
                | Q(assignments__employee=user, assignments__unassigned_at__isnull=True)
            ).distinct()

        if user.role == Role.MANAGER:
            # Own projects, projects they were put on, and their reports' work.
            return self.filter(
                Q(owner=user)
                | Q(assignments__employee=user, assignments__unassigned_at__isnull=True)
                | Q(owner__manager=user)
            ).distinct()

        # Employees: a live assignment, or nothing.
        return self.filter(
            assignments__employee=user,
            assignments__unassigned_at__isnull=True,
        ).distinct()


class ProjectManager(models.Manager.from_queryset(ProjectQuerySet)):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class Project(MarkdownFieldsMixin, UUIDModel, TimeStampedModel, SoftDeleteModel):
    MARKDOWN_FIELDS = [("description_md", "description_html")]

    code = models.CharField(max_length=32, unique=True, help_text="e.g. EPP-2026-014")
    name = models.CharField(max_length=200)
    description_md = models.TextField(blank=True)
    description_html = models.TextField(blank=True, editable=False)

    status = models.CharField(
        max_length=16, choices=ProjectStatus.choices, default=ProjectStatus.DRAFT, db_index=True
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="owned_projects",
        help_text="The manager accountable for this project.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_projects"
    )

    start_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)

    objects = ProjectManager()
    all_objects = models.Manager.from_queryset(ProjectQuerySet)()

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("assign_project", "Can assign an employee to a project"),
            ("unassign_project", "Can remove an employee from a project"),
            ("view_all_projects", "Can view every project"),
            ("archive_project", "Can archive a project"),
            ("change_project_status", "Can change a project's status"),
            ("transfer_project", "Can hand a project to a different owner"),
        ]

    def __str__(self):
        return f"{self.code} {self.name}"

    def clean(self):
        super().clean()
        if self.start_date and self.due_date and self.start_date > self.due_date:
            raise ValidationError({"due_date": "Due date cannot fall before the start date."})

    @property
    def accepts_assignments(self):
        return self.status in ASSIGNABLE_STATUSES

    @property
    def is_overdue(self):
        closed = {ProjectStatus.COMPLETED, ProjectStatus.ARCHIVED}
        return bool(self.due_date and self.due_date < now().date() and self.status not in closed)

    def active_assignments(self):
        return self.assignments.filter(unassigned_at__isnull=True)

    def is_member(self, user):
        """Live membership. The invariant every task assignment rests on."""
        return self.assignments.filter(employee=user, unassigned_at__isnull=True).exists()


class ProjectAssignmentQuerySet(models.QuerySet):
    def active(self):
        return self.filter(unassigned_at__isnull=True)


class ProjectAssignment(UUIDModel, TimeStampedModel):
    """Puts an employee on a project.

    Removal is soft (`unassigned_at`) so that past updates keep the context in
    which they were written.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="assignments")
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="project_assignments"
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="project_assignments_made"
    )
    role_on_project = models.CharField(
        max_length=16, choices=ProjectRole.choices, default=ProjectRole.CONTRIBUTOR
    )
    allocation_percent = models.PositiveSmallIntegerField(
        default=100,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text="Share of this employee's capacity, 1-100.",
    )
    assigned_at = models.DateTimeField(default=now)
    unassigned_at = models.DateTimeField(null=True, blank=True)

    objects = ProjectAssignmentQuerySet.as_manager()

    class Meta:
        ordering = ["-assigned_at"]
        constraints = [
            # Partial unique: an employee can hold only one *live* assignment per
            # project, but historic (unassigned) rows may repeat. This backstops
            # the form check against a race between two managers.
            models.UniqueConstraint(
                fields=["project", "employee"],
                condition=Q(unassigned_at__isnull=True),
                name="unique_active_project_assignment",
            ),
        ]

    def __str__(self):
        return f"{self.employee} on {self.project.code}"

    @property
    def is_active(self):
        return self.unassigned_at is None

    def unassign(self):
        if self.is_active:
            self.unassigned_at = now()
            self.save(update_fields=["unassigned_at"])


class ProjectRepository(UUIDModel, TimeStampedModel):
    """Where a project's code lives.

    A link, not an integration — see apps/projects/repos.py and
    references/architecture.md §5.7.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="repositories")
    provider = models.CharField(
        max_length=16, choices=RepoProvider.choices, default=RepoProvider.GITHUB
    )
    url = models.URLField(max_length=300, help_text="e.g. https://github.com/acme/portal")
    default_branch = models.CharField(max_length=255, default="main")
    is_primary = models.BooleanField(
        default=True, help_text="The repository a task's branch is assumed to live in."
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="repositories_added"
    )

    class Meta:
        ordering = ["-is_primary", "created_at"]
        verbose_name_plural = "project repositories"
        constraints = [
            models.UniqueConstraint(fields=["project", "url"], name="unique_repo_per_project"),
        ]

    def __str__(self):
        return self.short_name

    def clean(self):
        super().clean()
        # Full validation, not just a URLField's shape check: the scheme and host
        # rules are what stop a javascript: URL becoming stored XSS when a
        # template renders this as a link.
        self.url = validate_repo_url(self.url, self.provider)
        validate_branch_name(self.default_branch)

    def save(self, *args, **kwargs):
        # Enforced here too — the admin and any future import path bypass forms.
        self.url = validate_repo_url(self.url, self.provider)
        super().save(*args, **kwargs)

    @property
    def short_name(self):
        """`acme/portal` rather than the whole URL."""
        path = urlparse(self.url).path.strip("/")
        return path or self.url

    def branch_link(self, branch):
        return branch_url(self.url, self.provider, branch)

    def compare_link(self, branch):
        return compare_url(self.url, self.provider, branch, self.default_branch)

    def pull_request_link(self, branch):
        return pull_request_url(self.url, self.provider, branch, self.default_branch)


class Milestone(UUIDModel, TimeStampedModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="milestones")
    name = models.CharField(max_length=200)
    due_date = models.DateField(null=True, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "due_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "name"], name="unique_milestone_per_project"
            ),
        ]

    def __str__(self):
        return f"{self.project.code}: {self.name}"
