"""Project team operations.

Assignment is the only thing in the system that grants an employee visibility
(references/architecture.md §6.1), so every path that creates or ends one goes
through here and leaves an audit trail.
"""

from django.db import transaction
from django.db.models import Case, Count, Q, When
from django.utils.timezone import now

from apps.accounts.models import OWNER_ROLES, Role, User
from apps.core import policy
from apps.core.models import AuditAction, record_audit

from .models import ProjectAssignment

#: An employee's live allocation may not exceed this (§7, project rule 6).
MAX_ALLOCATION_PERCENT = 100


def _usable_people():
    return User.objects.filter(is_active=True, email_verified_at__isnull=False)


def assignable_employees(project, actor=None):
    """Candidates for a project's team.

    Doubles as the employee directory managers use to find new registrations —
    without somewhere for sign-ups to surface, open registration quietly fails
    (§6.1). Unassigned people are ordered first for exactly that reason.

    Employees for everyone. Beyond that, exactly who policy.can_assign_project
    rule 4 allows `actor` to add: any non-employee for an administrator, the
    managers in their own line for a director. The form re-checks the policy on
    submit; this only decides what renders.

    Already-assigned members are excluded rather than shown-and-rejected: an
    option that cannot be chosen has no business rendering (enforcement layer 2).
    """
    already_on = ProjectAssignment.objects.filter(
        project=project, unassigned_at__isnull=True
    ).values("employee_id")

    eligible = Q(role=Role.EMPLOYEE)
    if policy.is_administrator(actor):
        eligible = Q()
    elif policy.is_director(actor):
        eligible |= Q(role=Role.MANAGER, pk__in=actor.reporting_chain_ids())

    return (
        _usable_people()
        .filter(eligible)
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


def eligible_owners(actor):
    """Who `actor` may make accountable for a project — the owner dropdown.

    Mirrors policy.can_set_project_owner: anyone eligible for an administrator;
    themselves plus the managers and directors below them for a director.
    """
    owners = _usable_people().filter(role__in=OWNER_ROLES)
    if not policy.is_administrator(actor):
        owners = owners.filter(pk__in={actor.pk, *actor.reporting_chain_ids()})
    return owners.order_by("full_name")


def change_owner(project, new_owner, actor, request=None):
    """Hand a project over. Callers have passed can_set_project_owner."""
    previous = project.owner
    if previous.pk == new_owner.pk:
        return False

    project.owner = new_owner
    project.save(update_fields=["owner", "updated_at"])
    record_audit(
        AuditAction.PROJECT_OWNER_CHANGED,
        actor=actor,
        target=project,
        request=request,
        previous=str(previous),
        previous_id=str(previous.pk),
        new=str(new_owner),
        new_id=str(new_owner.pk),
    )
    return True


@transaction.atomic
def delete_project(project, actor, request=None):
    """Soft-delete a project and its tasks, stamped with one shared timestamp.

    The shared stamp is what lets a restore bring back exactly the tasks that
    went with the project, and not ones deleted on their own earlier.
    """
    from apps.tasks.models import Task

    stamp = now()
    tasks = Task.objects.filter(project=project)
    task_count = tasks.count()
    tasks.update(deleted_at=stamp)
    project.deleted_at = stamp
    project.save(update_fields=["deleted_at"])

    record_audit(
        AuditAction.PROJECT_DELETED,
        actor=actor,
        target=project,
        request=request,
        tasks_deleted=task_count,
    )
    return task_count


@transaction.atomic
def restore_project(project, actor, request=None):
    from apps.tasks.models import Task

    if project.deleted_at is None:
        return 0
    restored = Task.all_objects.filter(project=project, deleted_at=project.deleted_at).update(
        deleted_at=None
    )
    project.restore()
    record_audit(
        AuditAction.PROJECT_RESTORED,
        actor=actor,
        target=project,
        request=request,
        tasks_restored=restored,
    )
    return restored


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
