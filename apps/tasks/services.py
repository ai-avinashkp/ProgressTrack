"""Task assignment and status operations.

The membership invariant lives in `apps.core.policy.can_assign_task`, not here.
This module handles the quantitative rules (§7 task rules 5-7) and the writes.
"""

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils.timezone import now

from apps.accounts.models import Role, User
from apps.core.models import AuditAction, record_audit
from apps.core.queue import enqueue

from .models import (
    CLOSED_STATUSES,
    ESTIMATE_REQUIRED_PRIORITIES,
    WIP_STATUSES,
    TaskAssignment,
    TaskBlock,
    TaskStatus,
)

#: Which status a task may move to, from each status. Reopening a closed task is
#: a separate, permissioned action — hence the empty sets, not a route back.
ALLOWED_TRANSITIONS = {
    TaskStatus.TODO: {TaskStatus.IN_PROGRESS, TaskStatus.BLOCKED, TaskStatus.CANCELLED},
    TaskStatus.IN_PROGRESS: {
        TaskStatus.TODO,
        TaskStatus.BLOCKED,
        TaskStatus.IN_REVIEW,
        TaskStatus.CANCELLED,
    },
    TaskStatus.BLOCKED: {TaskStatus.TODO, TaskStatus.IN_PROGRESS, TaskStatus.CANCELLED},
    TaskStatus.IN_REVIEW: {TaskStatus.IN_PROGRESS, TaskStatus.DONE, TaskStatus.CANCELLED},
    TaskStatus.DONE: set(),
    TaskStatus.CANCELLED: set(),
}

#: An employee may drive their own task across the board, but not declare it
#: finished or abandoned. Completion follows from a manager approving an update;
#: cancellation is a management decision.
MANAGER_ONLY_STATUSES = {TaskStatus.DONE, TaskStatus.CANCELLED}


def allowed_transitions_for(task, user):
    """Statuses `user` may move `task` to right now."""
    options = set(ALLOWED_TRANSITIONS.get(TaskStatus(task.status), set()))

    from apps.core import policy

    if not policy.manages_project(user, task.project):
        options -= MANAGER_ONLY_STATUSES

    return options


def active_task_count(employee):
    """Tasks counting against the employee's WIP limit (§7, task rule 5)."""
    return TaskAssignment.objects.filter(
        employee=employee,
        unassigned_at__isnull=True,
        task__status__in=WIP_STATUSES,
        task__deleted_at__isnull=True,
    ).count()


def wip_limit():
    return settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE


def assignable_employees_for_task(task):
    """Candidates for a task: the project's live members, minus current holders.

    Starting from project membership rather than from all employees is what
    makes the §7 rule-2 invariant visible in the UI — someone who is not on the
    project simply has no row here to pick.
    """
    already_on = TaskAssignment.objects.filter(task=task, unassigned_at__isnull=True).values(
        "employee_id"
    )

    return (
        User.objects.filter(
            role=Role.EMPLOYEE,
            is_active=True,
            email_verified_at__isnull=False,
            project_assignments__project=task.project,
            project_assignments__unassigned_at__isnull=True,
        )
        .exclude(pk__in=already_on)
        .annotate(
            wip=Count(
                "task_assignments",
                filter=Q(
                    task_assignments__unassigned_at__isnull=True,
                    task_assignments__task__status__in=WIP_STATUSES,
                    task_assignments__task__deleted_at__isnull=True,
                ),
                distinct=True,
            )
        )
        .order_by("wip", "full_name")
        .distinct()
    )


def assign_task(task, employee, assigned_by, request=None, override_reason=""):
    assignment = TaskAssignment.objects.create(
        task=task, employee=employee, assigned_by=assigned_by
    )

    record_audit(
        AuditAction.TASK_ASSIGNED,
        actor=assigned_by,
        target=task,
        request=request,
        employee=str(employee),
        employee_id=str(employee.pk),
        project=task.project.code,
    )

    if override_reason:
        record_audit(
            AuditAction.LIMIT_OVERRIDDEN,
            actor=assigned_by,
            target=task,
            request=request,
            limit="active_tasks",
            employee=str(employee),
            active_after=active_task_count(employee),
            cap=wip_limit(),
            reason=override_reason,
        )

    from apps.notifications.tasks import notify_assignee

    transaction.on_commit(lambda: enqueue(notify_assignee, str(assignment.pk)))
    return assignment


def unassign_task(assignment, actor, request=None):
    """Soft removal. Returns False if it had already ended."""
    if not assignment.is_active:
        return False

    assignment.unassigned_at = now()
    assignment.save(update_fields=["unassigned_at"])

    record_audit(
        AuditAction.TASK_UNASSIGNED,
        actor=actor,
        target=assignment.task,
        request=request,
        employee=str(assignment.employee),
        employee_id=str(assignment.employee_id),
    )
    return True


@transaction.atomic
def change_status(task, new_status, actor, request=None, block_reason="", block_note=""):
    """Move a task, keeping its waiting history in step.

    Entering BLOCKED opens a TaskBlock with the reason; leaving it — for any
    status, including a manager cancelling — closes it, so the time spent
    waiting is known.
    """
    previous_status = task.status
    previous = task.get_status_display()
    extra = {}

    if previous_status == TaskStatus.BLOCKED and new_status != TaskStatus.BLOCKED:
        block = task.current_block
        if block is not None:
            block.resolved_at = now()
            block.resolved_by = actor
            block.save(update_fields=["resolved_at", "resolved_by"])
            extra["waited_hours"] = round(block.duration.total_seconds() / 3600, 1)
            extra["waited_on"] = block.get_reason_display()

    task.status = new_status
    task.save(update_fields=["status", "updated_at"])

    if new_status == TaskStatus.BLOCKED:
        block = TaskBlock.objects.create(
            task=task, reason=block_reason, note=block_note.strip(), raised_by=actor
        )
        extra["reason"] = block.get_reason_display()
        extra["note"] = block.note

    record_audit(
        AuditAction.TASK_STATUS_CHANGED,
        actor=actor,
        target=task,
        request=request,
        previous=previous,
        new=task.get_status_display(),
        **extra,
    )
    return task


def waiting_by_reason(tasks):
    """Count open waits by reason — "4 waiting on requirements" — for dashboards."""
    return (
        TaskBlock.objects.filter(task__in=tasks, resolved_at__isnull=True)
        .values("reason")
        .annotate(count=Count("id"))
        .order_by("-count")
    )


def reopen_task(task, actor, reason="", request=None):
    """Pull a closed task back to IN_PROGRESS."""
    previous = task.get_status_display()
    task.status = TaskStatus.IN_PROGRESS
    task.save(update_fields=["status", "updated_at"])

    record_audit(
        AuditAction.TASK_REOPENED,
        actor=actor,
        target=task,
        request=request,
        previous=previous,
        reason=reason,
    )
    return task


def delete_task(task, actor, request=None):
    """Soft delete. Updates and subtasks stay in the database untouched — the
    append-only log is not rewritten, only taken out of view with its task."""
    task.delete()
    record_audit(
        AuditAction.TASK_DELETED,
        actor=actor,
        target=task,
        request=request,
        project=task.project.code,
    )


def restore_task(task, actor, request=None):
    if task.deleted_at is None:
        return False
    task.restore()
    record_audit(
        AuditAction.TASK_RESTORED,
        actor=actor,
        target=task,
        request=request,
        project=task.project.code,
    )
    return True


def needs_estimate(task):
    """§7 task rule 7 — high-priority work without an estimate cannot be planned."""
    return task.priority in ESTIMATE_REQUIRED_PRIORITIES and task.estimated_hours is None


def group_by_status(tasks):
    """Order a task list for the board, open work first."""
    order = [
        TaskStatus.IN_PROGRESS,
        TaskStatus.BLOCKED,
        TaskStatus.IN_REVIEW,
        TaskStatus.TODO,
        TaskStatus.DONE,
        TaskStatus.CANCELLED,
    ]
    buckets = {status: [] for status in order}
    for task in tasks:
        buckets[TaskStatus(task.status)].append(task)

    return [
        {
            "status": status,
            "label": TaskStatus(status).label,
            "tasks": buckets[status],
            "is_closed": status in CLOSED_STATUSES,
        }
        for status in order
        if buckets[status]
    ]
