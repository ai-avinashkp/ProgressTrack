"""Tasks, their assignment, and the progress updates employees write.

TaskUpdate is the core artifact of the whole system: what an employee did, in
Markdown, with screenshots as evidence. Once submitted it is append-only.
"""

import uuid

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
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
from apps.projects.models import Milestone, Project
from apps.projects.repos import validate_branch_name


class TaskStatus(models.TextChoices):
    # The stored values never change; only the labels people read do. BLOCKED
    # and IN_REVIEW were relabelled in Phase 4c to say what they mean.
    TODO = "TODO", "To do"
    IN_PROGRESS = "IN_PROGRESS", "In progress"
    BLOCKED = "BLOCKED", "Waiting on something"
    IN_REVIEW = "IN_REVIEW", "Ready for review"
    DONE = "DONE", "Done"
    CANCELLED = "CANCELLED", "Cancelled"


#: One line per status, shown beside the choices so nobody has to guess.
STATUS_HELP = {
    TaskStatus.TODO: "Assigned, not being worked on right now.",
    TaskStatus.IN_PROGRESS: "Being worked on. Counts towards the in-progress limit.",
    TaskStatus.BLOCKED: "Can't continue until something outside your control arrives. "
    "Say what it is.",
    TaskStatus.IN_REVIEW: "Finished from your side; your manager checks it next.",
    TaskStatus.DONE: "Accepted as complete. Closes the task.",
    TaskStatus.CANCELLED: "Dropped. Closes the task and stops further updates.",
}


class BlockReason(models.TextChoices):
    """Why a task is waiting. A fixed list, so stuck work can be counted by cause."""

    REQUIREMENT = "REQUIREMENT", "Requirement missing or unclear"
    DEPENDENCY = "DEPENDENCY", "Dependency not ready (component or other task)"
    ACCESS = "ACCESS", "Access or credentials needed"
    DECISION = "DECISION", "Decision needed"
    EXTERNAL = "EXTERNAL", "External party"
    OTHER = "OTHER", "Other"


#: A task in one of these states takes no further assignment or updates.
CLOSED_STATUSES = {TaskStatus.DONE, TaskStatus.CANCELLED}

#: What counts against an employee's WIP limit (§7, task rule 5).
WIP_STATUSES = {TaskStatus.IN_PROGRESS}


class Priority(models.TextChoices):
    LOW = "LOW", "Low"
    MEDIUM = "MEDIUM", "Medium"
    HIGH = "HIGH", "High"
    URGENT = "URGENT", "Urgent"


#: Priorities that require an effort estimate before assignment (§7, rule 7).
ESTIMATE_REQUIRED_PRIORITIES = {Priority.HIGH, Priority.URGENT}


class UpdateStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    SUBMITTED = "SUBMITTED", "Submitted"
    APPROVED = "APPROVED", "Approved"
    CHANGES_REQUESTED = "CHANGES_REQUESTED", "Changes requested"


class TaskQuerySet(SoftDeleteQuerySet):
    def visible_to(self, user):
        """Narrow to the tasks `user` may see.

        Note what this deliberately does *not* do for employees: being on a
        project does not reveal the project's tasks. Visibility is per-task, so
        an employee sees only the work actually handed to them.
        """
        if not user.is_authenticated:
            return self.none()

        if user.is_superuser or user.has_perm("tasks.view_all_tasks"):
            return self

        if user.role == Role.DIRECTOR:
            chain = user.reporting_chain_ids()
            visible = Q(project__owner_id__in={user.pk, *chain}) | Q(
                assignments__employee=user, assignments__unassigned_at__isnull=True
            )
            if user.has_perm("tasks.view_team_tasks"):
                # Anyone down the line, wherever the work lives.
                visible |= Q(
                    assignments__employee_id__in=chain,
                    assignments__unassigned_at__isnull=True,
                )
            return self.filter(visible).distinct()

        if user.role == Role.MANAGER:
            visible = Q(project__owner=user) | Q(
                assignments__employee=user, assignments__unassigned_at__isnull=True
            )
            if user.has_perm("tasks.view_team_tasks"):
                visible |= Q(
                    assignments__employee__manager=user,
                    assignments__unassigned_at__isnull=True,
                )
            return self.filter(visible).distinct()

        return self.filter(
            assignments__employee=user,
            assignments__unassigned_at__isnull=True,
        ).distinct()


class TaskManager(models.Manager.from_queryset(TaskQuerySet)):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class Task(MarkdownFieldsMixin, UUIDModel, TimeStampedModel, SoftDeleteModel):
    MARKDOWN_FIELDS = [("description_md", "description_html")]

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    milestone = models.ForeignKey(
        Milestone, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks"
    )

    title = models.CharField(max_length=200)
    description_md = models.TextField(blank=True)
    description_html = models.TextField(blank=True, editable=False)

    status = models.CharField(
        max_length=16, choices=TaskStatus.choices, default=TaskStatus.TODO, db_index=True
    )
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.MEDIUM)

    estimated_hours = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    due_date = models.DateField(null=True, blank=True)

    # Mirrors the most recently *approved* update. An employee's own claim never
    # moves this — only a manager's approval does.
    progress_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_tasks"
    )

    # Which branch this task's work happens on (§5.7). The repository itself is
    # on the project; a task only names the branch.
    branch_name = models.CharField(
        max_length=255,
        blank=True,
        validators=[validate_branch_name],
        help_text="e.g. feat/login-flow",
    )

    objects = TaskManager()
    all_objects = models.Manager.from_queryset(TaskQuerySet)()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # Overdue sweeps and reports: due date first, not the near-useless
            # deleted_at index SQLite otherwise picks (Phase 9 query-plan check).
            models.Index(fields=["due_date", "status"], name="task_due_status"),
        ]
        permissions = [
            ("assign_task", "Can assign a task to an employee"),
            ("reassign_task", "Can move a task to a different employee"),
            ("view_team_tasks", "Can view tasks of direct reports"),
            ("view_all_tasks", "Can view every task"),
            ("reopen_task", "Can reopen a completed task"),
        ]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if (
            self.due_date
            and self.project_id
            and self.project.due_date
            and self.due_date > self.project.due_date
        ):
            raise ValidationError({"due_date": "A task cannot be due after its project is due."})

    @property
    def is_closed(self):
        return self.status in CLOSED_STATUSES

    @property
    def is_overdue(self):
        return bool(self.due_date and self.due_date < now().date() and not self.is_closed)

    def active_assignments(self):
        return self.assignments.filter(unassigned_at__isnull=True)

    def is_assigned_to(self, user):
        return self.assignments.filter(employee=user, unassigned_at__isnull=True).exists()

    @property
    def current_block(self):
        """What this task is waiting on right now, or None."""
        return self.blocks.filter(resolved_at__isnull=True).select_related("raised_by").first()

    def last_approved_update(self):
        return self.updates.filter(status=UpdateStatus.APPROVED).order_by("-submitted_at").first()

    # -- progress ----------------------------------------------------------

    def recalculate_progress(self, save=True):
        """Recompute progress from finished subtasks.

        This is the whole point of subtasks: progress is *counted*, not claimed.
        A self-reported percentage is the weakest possible signal — the classic
        "90% done for 90% of the schedule" — whereas finished units of work
        cannot be flattered.

        A task with no subtasks keeps whatever its last approved update carried,
        so the field never silently resets to zero for work tracked the old way.
        """
        total = self.subtasks.count()

        if total:
            done = self.subtasks.filter(status=SubtaskStatus.DONE).count()
            percent = round(100 * done / total)
        else:
            approved = self.last_approved_update()
            percent = approved.progress_percent if approved else self.progress_percent

        if percent != self.progress_percent:
            self.progress_percent = percent
            if save:
                # update_fields: never write the whole row from a signal, or a
                # concurrent edit elsewhere gets clobbered.
                super().save(update_fields=["progress_percent", "updated_at"])

        return percent

    @property
    def has_subtasks(self):
        return self.subtasks.exists()

    @property
    def open_subtask_count(self):
        return self.subtasks.exclude(status=SubtaskStatus.DONE).count()

    @property
    def repository(self):
        """The project's primary repository, if it has one."""
        return self.project.repositories.filter(is_primary=True).first()

    def branch_links(self):
        """(branch, compare, pull-request) URLs, or Nones when unavailable."""
        repo = self.repository
        if not repo or not self.branch_name:
            return {"repo": repo, "branch": None, "compare": None, "pull_request": None}
        return {
            "repo": repo,
            "branch": repo.branch_link(self.branch_name),
            "compare": repo.compare_link(self.branch_name),
            "pull_request": repo.pull_request_link(self.branch_name),
        }


class SubtaskStatus(models.TextChoices):
    # Same wording as the task-level status, so the two never disagree.
    TODO = "TODO", "To do"
    IN_PROGRESS = "IN_PROGRESS", "In progress"
    BLOCKED = "BLOCKED", "Waiting on something"
    DONE = "DONE", "Done"


class Subtask(MarkdownFieldsMixin, UUIDModel, TimeStampedModel, SoftDeleteModel):
    """One thing someone actually does.

    Where the manager's instructions and the employee's account of the work meet:
    `guidance_md` is written by the manager before the work, `completion_md` by
    the employee after it.

    The employee owns this record's status — they may tick, untick and re-status
    freely, because a person must be able to correct themselves. The manager owns
    the parent Task's status. Same division as §7, one level down: an employee
    may say "I finished this piece", never "this task is Done".
    """

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="subtasks")
    title = models.CharField(max_length=255)

    MARKDOWN_FIELDS = [
        ("guidance_md", "guidance_html"),
        ("completion_md", "completion_html"),
    ]

    # Manager -> employee: what to do, and tips for doing it.
    guidance_md = models.TextField(
        blank=True, help_text="What to do, and any tips. Written by the manager."
    )
    guidance_html = models.TextField(blank=True, editable=False)

    # Employee -> manager: what I did, and how I did it.
    completion_md = models.TextField(
        blank=True, help_text="What you did and how you did it. Required to mark this done."
    )
    completion_html = models.TextField(blank=True, editable=False)

    status = models.CharField(
        max_length=16, choices=SubtaskStatus.choices, default=SubtaskStatus.TODO, db_index=True
    )
    order = models.PositiveSmallIntegerField(default=0)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_subtasks"
    )
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="completed_subtasks",
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["order", "created_at"]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        # The rule that makes the checkbox mean something: a completion claim
        # with no account of the work is a number, not evidence.
        if self.status == SubtaskStatus.DONE and not self.completion_md.strip():
            raise ValidationError(
                {"completion_md": "Say what you did and how before marking this done."}
            )

    @property
    def is_done(self):
        return self.status == SubtaskStatus.DONE

    @property
    def is_documented(self):
        return bool(self.completion_md.strip())

    def mark_done(self, by):
        self.status = SubtaskStatus.DONE
        self.completed_by = by
        self.completed_at = now()
        self.save(update_fields=["status", "completed_by", "completed_at", "updated_at"])

    def reopen(self, status=SubtaskStatus.IN_PROGRESS):
        """Untick. The explanation is kept — it is still true of the work done."""
        self.status = status
        self.completed_by = None
        self.completed_at = None
        self.save(update_fields=["status", "completed_by", "completed_at", "updated_at"])


class TaskBlock(UUIDModel):
    """One spell of a task waiting on something: why, since when, until when.

    Opened when a task moves to BLOCKED, closed when it moves anywhere else.
    Kept after it closes, so a task's history shows every wait and how long it
    lasted — and so stuck work can be counted by reason across a team.
    """

    task = models.ForeignKey("Task", on_delete=models.CASCADE, related_name="blocks")
    reason = models.CharField(max_length=16, choices=BlockReason.choices)
    note = models.CharField(max_length=300, help_text="What exactly is missing.")
    raised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="blocks_raised"
    )
    raised_at = models.DateTimeField(default=now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="blocks_resolved",
    )

    class Meta:
        ordering = ["-raised_at"]
        constraints = [
            # A task waits on one thing at a time; a second open row would make
            # "what is it waiting on?" ambiguous.
            models.UniqueConstraint(
                fields=["task"],
                condition=Q(resolved_at__isnull=True),
                name="one_open_block_per_task",
            ),
        ]

    def __str__(self):
        return f"{self.task} waiting: {self.get_reason_display()}"

    @property
    def is_open(self):
        return self.resolved_at is None

    @property
    def duration(self):
        return (self.resolved_at or now()) - self.raised_at


class TaskAssignmentQuerySet(models.QuerySet):
    def active(self):
        return self.filter(unassigned_at__isnull=True)


class TaskAssignment(UUIDModel, TimeStampedModel):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="assignments")
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_assignments"
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="task_assignments_made"
    )
    assigned_at = models.DateTimeField(default=now)
    unassigned_at = models.DateTimeField(null=True, blank=True)

    objects = TaskAssignmentQuerySet.as_manager()

    class Meta:
        ordering = ["-assigned_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["task", "employee"],
                condition=Q(unassigned_at__isnull=True),
                name="unique_active_task_assignment",
            ),
        ]

    def __str__(self):
        return f"{self.employee} on {self.task.title}"

    @property
    def is_active(self):
        return self.unassigned_at is None

    def unassign(self):
        if self.is_active:
            self.unassigned_at = now()
            self.save(update_fields=["unassigned_at"])


class TaskUpdateQuerySet(SoftDeleteQuerySet):
    def visible_to(self, user):
        if not user.is_authenticated:
            return self.none()

        # Someone else's draft is never visible — to anyone, administrators
        # included (policy.can_view_update). It joins the record on submission.
        published = self.exclude(Q(status=UpdateStatus.DRAFT) & ~Q(author=user))

        if user.is_superuser or user.has_perm("tasks.view_all_updates"):
            return published

        if user.role == Role.DIRECTOR:
            scope = {user.pk, *user.reporting_chain_ids()}
            return published.filter(
                Q(task__project__owner_id__in=scope) | Q(author=user)
            ).distinct()

        if user.role == Role.MANAGER:
            return published.filter(Q(task__project__owner=user) | Q(author=user)).distinct()

        # Employees see updates on tasks assigned to them, plus anything they
        # wrote (which survives being unassigned from the task afterwards).
        return published.filter(
            Q(author=user)
            | Q(task__assignments__employee=user, task__assignments__unassigned_at__isnull=True)
        ).distinct()

    def pending_review(self):
        return self.filter(status=UpdateStatus.SUBMITTED)


class TaskUpdateManager(models.Manager.from_queryset(TaskUpdateQuerySet)):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class TaskUpdate(MarkdownFieldsMixin, UUIDModel, TimeStampedModel, SoftDeleteModel):
    """What an employee did, in their own words, with evidence.

    Append-only once submitted: corrections are new updates, never edits. A
    progress log that can be rewritten after the fact is not an audit trail.
    """

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="updates")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="task_updates"
    )

    MARKDOWN_FIELDS = [("body_md", "body_html"), ("blockers_md", "blockers_html")]

    body_md = models.TextField(help_text="Markdown, as typed. The source of truth.")
    # Generated by the sanitizer in Phase 6 and never accepted from a client.
    body_html = models.TextField(blank=True, editable=False)
    # Separate field rather than a heading inside body_md, so blockers are
    # queryable for the manager's "who is stuck" view.
    blockers_md = models.TextField(blank=True)
    blockers_html = models.TextField(blank=True, editable=False)

    hours_spent = models.DecimalField(
        max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    progress_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    # Progress going backwards is allowed, but never silently (§7, rule 4).
    is_regression = models.BooleanField(default=False)
    regression_reason = models.TextField(blank=True)

    status = models.CharField(
        max_length=20, choices=UpdateStatus.choices, default=UpdateStatus.DRAFT, db_index=True
    )
    # The day the work happened, which is not the day it was written up.
    work_date = models.DateField(default=None, null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)

    objects = TaskUpdateManager()
    all_objects = models.Manager.from_queryset(TaskUpdateQuerySet)()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # One open draft per person per task: "Write update" reopens it
            # rather than scattering half-finished drafts.
            models.UniqueConstraint(
                fields=["task", "author"],
                condition=Q(status="DRAFT", deleted_at__isnull=True),
                name="one_draft_per_author_per_task",
            ),
        ]
        indexes = [
            # The review queue: submitted, oldest first — no sort step.
            models.Index(fields=["status", "submitted_at"], name="update_status_submitted"),
            # A person's updates over a period: reports, digest, reminders.
            models.Index(fields=["author", "submitted_at"], name="update_author_submitted"),
        ]
        permissions = [
            ("review_update", "Can approve or request changes on an update"),
            ("view_all_updates", "Can view every update"),
            ("export_updates", "Can export updates"),
        ]

    def __str__(self):
        return f"Update on {self.task.title} by {self.author}"

    def clean(self):
        super().clean()
        if self.is_regression and not self.regression_reason.strip():
            raise ValidationError({"regression_reason": "Explain why progress went backwards."})

    @property
    def is_editable(self):
        """Only drafts. Everything else is history."""
        return self.status == UpdateStatus.DRAFT

    @property
    def is_awaiting_review(self):
        return self.status == UpdateStatus.SUBMITTED

    @property
    def review_or_none(self):
        """The manager's decision, if any (the reverse OneToOne raises otherwise)."""
        try:
            return self.review
        except ObjectDoesNotExist:
            return None

    def mark_submitted(self):
        self.status = UpdateStatus.SUBMITTED
        self.submitted_at = now()
        self.save(update_fields=["status", "submitted_at"])


def screenshot_upload_path(instance, filename):
    """media/screenshots/<project>/<task>/<yyyy>/<mm>/<uuid>.<ext>

    The user's filename is discarded: it is attacker-controlled, may collide,
    and can carry a misleading extension.
    """
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    task = instance.parent_task
    stamp = now()
    return (
        f"screenshots/{task.project.code}/{task.pk}/"
        f"{stamp:%Y}/{stamp:%m}/{uuid.uuid4()}.{extension}"
    )


class Screenshot(UUIDModel, TimeStampedModel):
    """Evidence, attached to a subtask or to a periodic update.

    Normally a subtask: evidence belongs next to the specific piece of work it
    evidences. The `update` FK stays for the periodic summary layer, and a check
    constraint enforces exactly one parent — a screenshot belonging to both, or
    to neither, is a bug waiting to be rendered somewhere it should not be.

    Not a public file. Phase 6 serves these through a permission-checked view;
    an unguarded MEDIA_URL would make every screenshot readable by URL alone.
    """

    subtask = models.ForeignKey(
        "Subtask", null=True, blank=True, on_delete=models.CASCADE, related_name="screenshots"
    )
    update = models.ForeignKey(
        TaskUpdate, null=True, blank=True, on_delete=models.CASCADE, related_name="screenshots"
    )
    image = models.ImageField(upload_to=screenshot_upload_path)
    thumbnail = models.ImageField(upload_to="thumbnails/", null=True, blank=True)
    caption = models.CharField(max_length=255, blank=True)

    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    byte_size = models.PositiveIntegerField(null=True, blank=True)
    content_type = models.CharField(max_length=64, blank=True)
    # Set from the file's actual bytes, for per-update deduplication.
    checksum_sha256 = models.CharField(max_length=64, blank=True, db_index=True)

    order = models.PositiveSmallIntegerField(default=0)
    # False until tasks.process_screenshot has built the thumbnail. (EXIF is
    # stripped earlier, in the upload request itself — never left to a queue.)
    is_processed = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["update", "checksum_sha256"],
                condition=~Q(checksum_sha256="") & Q(update__isnull=False),
                name="unique_screenshot_per_update",
            ),
            models.UniqueConstraint(
                fields=["subtask", "checksum_sha256"],
                condition=~Q(checksum_sha256="") & Q(subtask__isnull=False),
                name="unique_screenshot_per_subtask",
            ),
            # Exactly one parent. Belonging to both would make the permission
            # question ambiguous; belonging to neither would orphan the file.
            models.CheckConstraint(
                condition=(
                    Q(subtask__isnull=False, update__isnull=True)
                    | Q(subtask__isnull=True, update__isnull=False)
                ),
                name="screenshot_has_exactly_one_parent",
            ),
        ]

    def __str__(self):
        return self.caption or f"Screenshot {self.pk}"

    @property
    def parent_task(self):
        """The Task this evidence ultimately belongs to, whichever parent it has."""
        return self.subtask.task if self.subtask_id else self.update.task
