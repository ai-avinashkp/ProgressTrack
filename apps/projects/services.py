"""Project team operations.

Assignment is the only thing in the system that grants an employee visibility
(references/architecture.md §6.1), so every path that creates or ends one goes
through here and leaves an audit trail.
"""

from django.db.models import Case, Count, Q, When
from django.utils.timezone import now

from apps.accounts.models import Role, User
from apps.core.models import AuditAction, record_audit

from .models import ProjectAssignment

#: An employee's live allocation may not exceed this (§7, project rule 6).
MAX_ALLOCATION_PERCENT = 100


def assignable_employees(project):
    """Candidates for a project's team.

    Doubles as the employee directory managers use to find new registrations —
    without somewhere for sign-ups to surface, open registration quietly fails
    (§6.1). Unassigned people are ordered first for exactly that reason.

    Already-assigned members are excluded rather than shown-and-rejected: an
    option that cannot be chosen has no business rendering (enforcement layer 2).
    """
    already_on = ProjectAssignment.objects.filter(
        project=project, unassigned_at__isnull=True
    ).values("employee_id")

    return (
        User.objects.filter(
            role=Role.EMPLOYEE,
            is_active=True,
            email_verified_at__isnull=False,
        )
        .exclude(pk__in=already_on)
        .annotate(
            live_assignments=Count(
                "project_assignments",
                filter=Q(project_assignments__unassigned_at__isnull=True),
            )
        )
        .annotate(is_unassigned=Case(When(live_assignments=0, then=0), default=1))
        .order_by("is_unassigned", "full_name")
    )


def current_allocation(employee):
    """Sum of the employee's live allocation across all projects."""
    return sum(
        ProjectAssignment.objects.filter(employee=employee, unassigned_at__isnull=True).values_list(
            "allocation_percent", flat=True
        )
    )


def assign_employee(project, employee, assigned_by, request=None, override_reason="", **fields):
    """Create the assignment and record it.

    Callers must have passed policy.can_assign_project and the form checks
    first; this function performs the write, not the authorization.
    """
    assignment = ProjectAssignment.objects.create(
        project=project,
        employee=employee,
        assigned_by=assigned_by,
        **fields,
    )

    record_audit(
        AuditAction.PROJECT_ASSIGNED,
        actor=assigned_by,
        target=project,
        request=request,
        employee=str(employee),
        employee_id=str(employee.pk),
        allocation_percent=assignment.allocation_percent,
        role_on_project=assignment.role_on_project,
    )

    if override_reason:
        # Recorded separately: "who approved going over 100%, and why" is the
        # question asked months later, and it must be answerable.
        record_audit(
            AuditAction.LIMIT_OVERRIDDEN,
            actor=assigned_by,
            target=project,
            request=request,
            limit="allocation_percent",
            employee=str(employee),
            total_after=current_allocation(employee),
            reason=override_reason,
        )

    return assignment


def unassign_employee(assignment, actor, request=None):
    """End a live assignment. Soft, so history keeps its context.

    Returns False when the assignment had already ended, so a double-submitted
    form does not write a second audit event.
    """
    if not assignment.is_active:
        return False

    assignment.unassigned_at = now()
    assignment.save(update_fields=["unassigned_at"])

    record_audit(
        AuditAction.PROJECT_UNASSIGNED,
        actor=actor,
        target=assignment.project,
        request=request,
        employee=str(assignment.employee),
        employee_id=str(assignment.employee_id),
    )
    return True


def project_rollup(project, tasks):
    """Headline numbers for the project detail page.

    `tasks` is passed in already narrowed by `visible_to`, so a manager and an
    employee looking at the same project see counts consistent with the rows
    they can actually open.
    """
    from apps.tasks.models import CLOSED_STATUSES, TaskStatus

    total = len(tasks)
    done = sum(1 for t in tasks if t.status == TaskStatus.DONE)
    open_tasks = [t for t in tasks if t.status not in CLOSED_STATUSES]

    return {
        "total": total,
        "done": done,
        "open": len(open_tasks),
        "overdue": sum(1 for t in open_tasks if t.is_overdue),
        "blocked": sum(1 for t in tasks if t.status == TaskStatus.BLOCKED),
        # Mean of per-task progress. Weighting by estimate is a Phase 9 concern —
        # most tasks have no estimate yet, and a weighted mean over mostly-null
        # data reads as precision that isn't there.
        "percent": round(sum(t.progress_percent for t in tasks) / total) if total else 0,
    }
