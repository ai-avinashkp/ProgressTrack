"""Object-level authorization. The single source of truth for "may X do Y to Z".

Layer 3 of the design in references/architecture.md §6. Django permissions answer
"can this role *ever* do X"; only this module can answer "can *this* manager
assign *this* project".

Every function here is a plain predicate over (user, object). No request, no
queryset, no side effects — which is what makes them exhaustively testable, and
why they target 100% coverage.

Enforcement happens in three places, every time (see apps/core/mixins.py):
  1. the view      — 403 when a policy returns False
  2. the form      — queryset narrowing, so illegal choices never render
  3. the template  — {% can %}, to hide controls

Hiding a button is not enforcement. Only (1) is.
"""

from apps.accounts.models import Role
from apps.projects.models import ASSIGNABLE_STATUSES
from apps.tasks.models import CLOSED_STATUSES, TaskStatus, UpdateStatus

# ---------------------------------------------------------------------------
# Primitives
# ---------------------------------------------------------------------------


def _active(user):
    """Authenticated, active, and email-verified.

    Every predicate below starts here. An unverified or deactivated account is
    not merely short of permissions — it should not be acting at all.
    """
    return bool(user and user.is_authenticated and user.is_active and user.is_email_verified)


def is_administrator(user):
    return _active(user) and (user.is_superuser or user.role == Role.ADMIN)


def is_manager(user):
    return _active(user) and user.role == Role.MANAGER


def owns_project(user, project):
    """Accountable for the project, as opposed to merely working on it."""
    return _active(user) and project is not None and project.owner_id == user.pk


def manages_project(user, project):
    """May direct the work: the owner, or an administrator."""
    return owns_project(user, project) or is_administrator(user)


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def can_view_project(user, project):
    """Zero default access: membership or ownership, nothing else.

    A brand-new account satisfies none of these branches, which is the whole
    point of §6.1 — registration grants an identity, not visibility.
    """
    if not _active(user) or project is None:
        return False
    if is_administrator(user) or user.has_perm("projects.view_all_projects"):
        return True
    if owns_project(user, project):
        return True
    if is_manager(user) and project.owner and project.owner.manager_id == user.pk:
        return True
    return project.is_member(user)


def can_create_project(user):
    return _active(user) and user.has_perm("projects.add_project")


def can_edit_project(user, project):
    return (
        _active(user)
        and user.has_perm("projects.change_project")
        and manages_project(user, project)
    )


def can_archive_project(user, project):
    return (
        _active(user)
        and user.has_perm("projects.archive_project")
        and manages_project(user, project)
    )


def can_assign_project(user, project, employee=None):
    """§7, project rules 1-4.

    Rules 5-7 (already-assigned, allocation ceiling, due date in the future) are
    quantitative and live on the assignment form in Phase 3, where the manager
    can be shown *which* limit they hit. This function answers the prior
    question: is this actor allowed to put this person on this project at all.
    """
    # Rule 1 — actor holds the permission and manages the project.
    if not (_active(user) and user.has_perm("projects.assign_project")):
        return False
    if not manages_project(user, project):
        return False

    # Rule 2 — the project is in a state that accepts people.
    if project.status not in ASSIGNABLE_STATUSES:
        return False

    if employee is None:
        return True

    # Rule 3 — the target is a usable account.
    if not (employee.is_active and employee.is_email_verified):
        return False

    # Rule 4 — only employees are assigned as team members. Putting a manager on
    # a project as LEAD or REVIEWER is an administrator action, because it
    # affects who is allowed to review whom.
    if employee.role != Role.EMPLOYEE:
        return is_administrator(user)

    return True


def can_unassign_project(user, project):
    return (
        _active(user)
        and user.has_perm("projects.unassign_project")
        and manages_project(user, project)
    )


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def can_view_task(user, task):
    """Project membership does NOT imply task visibility.

    An employee on a project sees the project and its team, but only the tasks
    handed to them. Visibility is per-task, on purpose.
    """
    if not _active(user) or task is None:
        return False
    if is_administrator(user) or user.has_perm("tasks.view_all_tasks"):
        return True
    if manages_project(user, task.project):
        return True
    if task.is_assigned_to(user):
        return True
    # A manager may follow their direct reports' work.
    if is_manager(user) and user.has_perm("tasks.view_team_tasks"):
        return task.assignments.filter(
            employee__manager_id=user.pk, unassigned_at__isnull=True
        ).exists()
    return False


def can_create_task(user, project):
    return _active(user) and user.has_perm("tasks.add_task") and manages_project(user, project)


def can_edit_task(user, task):
    return (
        _active(user) and user.has_perm("tasks.change_task") and manages_project(user, task.project)
    )


def can_assign_task(user, task, employee=None):
    """§7, task rules 1-3. The project-membership invariant lives here.

    Rules 4-7 (date bounds, WIP limit, duplicate assignment, estimate required)
    are form-level in Phase 4. Rule 2 is not: it is the invariant the entire
    permission model rests on, so it belongs in the policy layer where nothing
    can route around it.
    """
    # Rule 1 — actor holds the permission and manages the parent project.
    if not (_active(user) and user.has_perm("tasks.assign_task")):
        return False
    if not manages_project(user, task.project):
        return False

    # Rule 3 — a finished or cancelled task takes no new owner.
    if task.status in CLOSED_STATUSES:
        return False

    if employee is None:
        return True

    if not (employee.is_active and employee.is_email_verified):
        return False

    # Rule 2 — THE invariant. A task assignment can never be used to smuggle
    # someone onto a project they are not a member of; if it could, every
    # visibility guarantee in §6.1 would be bypassable in one step.
    return task.project.is_member(employee)


def can_change_task_status(user, task):
    """Employees drive their own task through the board — but not to DONE.

    Completion is a manager's call, made by approving an update, so that an
    employee cannot mark their own work finished.
    """
    if not _active(user) or task is None:
        return False
    if task.status in CLOSED_STATUSES:
        return False
    return manages_project(user, task.project) or task.is_assigned_to(user)


def can_reopen_task(user, task):
    if not (_active(user) and user.has_perm("tasks.reopen_task")):
        return False
    return manages_project(user, task.project) and task.status in CLOSED_STATUSES


# ---------------------------------------------------------------------------
# Subtasks
# ---------------------------------------------------------------------------


def can_view_subtask(user, subtask):
    """Exactly the visibility of the parent task. No wider, no narrower."""
    return can_view_task(user, subtask.task) if subtask is not None else False


def can_manage_subtasks(user, task):
    """Write the brief: create, edit and reorder the checklist.

    The manager's half of a subtask (what to do, and tips) is theirs alone —
    an employee who could rewrite their own instructions could rewrite the
    standard they are judged against.
    """
    return can_edit_task(user, task)


def can_work_subtask(user, subtask):
    """Tick, untick, re-status, and write the account of the work.

    The assignee owns this, and so does the manager of the project — someone has
    to be able to correct a record when the employee has left or is unavailable.
    """
    if not _active(user) or subtask is None:
        return False
    if subtask.task.is_closed:
        return False
    return subtask.task.is_assigned_to(user) or manages_project(user, subtask.task.project)


# ---------------------------------------------------------------------------
# Repositories
# ---------------------------------------------------------------------------


def can_manage_repositories(user, project):
    """Link a project to its source. Same right as editing the project."""
    return can_edit_project(user, project)


# ---------------------------------------------------------------------------
# Updates
# ---------------------------------------------------------------------------


def can_create_update(user, task):
    """§7, submission rule 1: only someone actually assigned to the task."""
    if not (_active(user) and user.has_perm("tasks.add_taskupdate")):
        return False
    if task.status == TaskStatus.CANCELLED:
        return False
    return task.is_assigned_to(user)


def can_view_update(user, update):
    if not _active(user) or update is None:
        return False
    if is_administrator(user) or user.has_perm("tasks.view_all_updates"):
        return True
    if update.author_id == user.pk:
        return True
    if manages_project(user, update.task.project):
        return True
    return update.task.is_assigned_to(user)


def can_edit_update(user, update):
    """Drafts only, and only your own.

    The append-only rule: once an update is submitted it is history. A
    correction is a new update, which is why there is no author-plus-manager
    escape hatch here.
    """
    if not _active(user) or update is None:
        return False
    return update.author_id == user.pk and update.status == UpdateStatus.DRAFT


def can_review_update(user, update):
    """§7, review rules 1-3."""
    if not (_active(user) and user.has_perm("tasks.review_update")):
        return False
    # Rule 2 — never your own work, no matter how senior you are.
    if update.author_id == user.pk:
        return False
    # Rule 3 — only a submission is reviewable; drafts and decided updates are not.
    if update.status != UpdateStatus.SUBMITTED:
        return False
    # Rule 1 — the reviewer must manage the project the work belongs to.
    return manages_project(user, update.task.project)


def can_export_updates(user):
    return _active(user) and user.has_perm("tasks.export_updates")


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


def can_manage_roles(user, target=None):
    if not (_active(user) and user.has_perm("accounts.manage_roles")):
        return False
    # Changing your own role is how a compromised admin session becomes
    # permanent, and how an admin locks the last admin out by accident.
    is_self = target is not None and target.pk == user.pk
    return not is_self


def can_deactivate_user(user, target):
    if not (_active(user) and user.has_perm("accounts.deactivate_user")):
        return False
    return target.pk != user.pk


def can_view_audit_log(user):
    return _active(user) and user.has_perm("accounts.view_audit_log")


def can_view_employee_directory(user):
    """Managers need to find new registrations, or open registration fails.

    Without someone able to see the arrivals, sign-ups sit invisible and never
    get assigned anything (§6.1).
    """
    return _active(user) and (is_manager(user) or is_administrator(user))
