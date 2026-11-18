"""Exhaustive tests for apps/core/policy.py.

This module targets 100% coverage. It is the highest-value test surface in the
application: every visibility guarantee in the system reduces to one of these
predicates returning False.

Users are re-fetched with `refetch()` before permission assertions because
Django caches resolved permissions on the user instance — a stale cache would
make these tests pass for the wrong reason.
"""

import pytest

from apps.accounts.models import Role, User
from apps.core import policy
from apps.projects.models import ProjectStatus
from apps.tasks.models import TaskStatus, UpdateStatus
from tests.factories import (
    AdminFactory,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_project,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


def refetch(user):
    """Drop Django's per-instance permission cache."""
    return User.objects.get(pk=user.pk)


# ---------------------------------------------------------------------------
# Primitives
# ---------------------------------------------------------------------------


class TestActiveUser:
    def test_verified_active_user_passes(self, employee):
        assert policy._active(employee) is True

    def test_none_is_rejected(self):
        assert policy._active(None) is False

    def test_anonymous_is_rejected(self):
        from django.contrib.auth.models import AnonymousUser

        assert policy._active(AnonymousUser()) is False

    def test_deactivated_user_is_rejected(self, employee):
        employee.is_active = False
        assert policy._active(employee) is False

    def test_unverified_user_is_rejected(self, unverified_user):
        """Not merely short of permissions — should not be acting at all."""
        assert policy._active(unverified_user) is False


class TestRolePrimitives:
    def test_is_administrator(self, employee, manager, administrator):
        assert policy.is_administrator(administrator) is True
        assert policy.is_administrator(manager) is False
        assert policy.is_administrator(employee) is False

    def test_superuser_counts_as_administrator(self, employee):
        employee.is_superuser = True
        assert policy.is_administrator(employee) is True

    def test_is_manager(self, employee, manager, administrator):
        assert policy.is_manager(manager) is True
        assert policy.is_manager(employee) is False
        assert policy.is_manager(administrator) is False

    def test_owns_project(self, manager, employee):
        project = ProjectFactory(owner=manager)

        assert policy.owns_project(manager, project) is True
        assert policy.owns_project(employee, project) is False

    def test_owns_project_handles_none(self, manager):
        assert policy.owns_project(manager, None) is False

    def test_manages_project_covers_owner_and_administrator(self, manager, administrator):
        project = ProjectFactory(owner=manager)

        assert policy.manages_project(manager, project) is True
        assert policy.manages_project(administrator, project) is True

    def test_other_manager_does_not_manage_someone_elses_project(self, manager):
        project = ProjectFactory(owner=manager)
        other = ManagerFactory()

        assert policy.manages_project(other, project) is False


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


class TestCanViewProject:
    def test_new_employee_sees_nothing(self, employee):
        """The headline rule of §6.1: an account grants no visibility."""
        project = ProjectFactory()

        assert policy.can_view_project(refetch(employee), project) is False

    def test_assigned_employee_can_view(self, employee):
        project = ProjectFactory()
        assign_to_project(employee, project)

        assert policy.can_view_project(refetch(employee), project) is True

    def test_unassigned_employee_loses_visibility(self, employee):
        """Removal is soft, but access ends immediately."""
        project = ProjectFactory()
        assignment = assign_to_project(employee, project)
        assignment.unassign()

        assert policy.can_view_project(refetch(employee), project) is False

    def test_owner_can_view(self, manager):
        assert policy.can_view_project(refetch(manager), ProjectFactory(owner=manager)) is True

    def test_administrator_can_view_any_project(self, administrator):
        assert policy.can_view_project(refetch(administrator), ProjectFactory()) is True

    def test_manager_can_view_a_reports_project(self, manager):
        """A manager follows the work of the managers reporting to them."""
        junior = ManagerFactory(manager=manager)
        project = ProjectFactory(owner=junior)

        assert policy.can_view_project(refetch(manager), project) is True

    def test_unrelated_manager_cannot_view(self, manager):
        assert policy.can_view_project(refetch(manager), ProjectFactory()) is False

    def test_none_project_is_rejected(self, administrator):
        assert policy.can_view_project(administrator, None) is False

    def test_inactive_user_is_rejected(self, unverified_user):
        assert policy.can_view_project(unverified_user, ProjectFactory()) is False


class TestProjectMutation:
    def test_manager_can_create_employee_cannot(self, manager, employee):
        assert policy.can_create_project(refetch(manager)) is True
        assert policy.can_create_project(refetch(employee)) is False

    def test_only_the_owner_can_edit(self, manager, employee):
        project = ProjectFactory(owner=manager)

        assert policy.can_edit_project(refetch(manager), project) is True
        assert policy.can_edit_project(refetch(ManagerFactory()), project) is False
        assert policy.can_edit_project(refetch(employee), project) is False

    def test_archive_requires_permission_and_ownership(self, manager, administrator, employee):
        project = ProjectFactory(owner=manager)

        assert policy.can_archive_project(refetch(manager), project) is True
        assert policy.can_archive_project(refetch(administrator), project) is True
        assert policy.can_archive_project(refetch(employee), project) is False


class TestCanAssignProject:
    def test_owner_can_assign_a_verified_employee(self, manager, employee):
        project = ProjectFactory(owner=manager)

        assert policy.can_assign_project(refetch(manager), project, employee) is True

    def test_rule_1_non_owner_manager_cannot_assign(self, employee):
        project = ProjectFactory()

        assert policy.can_assign_project(refetch(ManagerFactory()), project, employee) is False

    def test_rule_1_employee_cannot_assign(self, employee):
        project = ProjectFactory()

        assert policy.can_assign_project(refetch(employee), project, employee) is False

    @pytest.mark.parametrize("status", [ProjectStatus.DRAFT, ProjectStatus.ACTIVE])
    def test_rule_2_open_statuses_accept_assignment(self, manager, employee, status):
        project = ProjectFactory(owner=manager, status=status)

        assert policy.can_assign_project(refetch(manager), project, employee) is True

    @pytest.mark.parametrize(
        "status", [ProjectStatus.ON_HOLD, ProjectStatus.COMPLETED, ProjectStatus.ARCHIVED]
    )
    def test_rule_2_closed_statuses_refuse_assignment(self, manager, employee, status):
        project = ProjectFactory(owner=manager, status=status)

        assert policy.can_assign_project(refetch(manager), project, employee) is False

    def test_rule_3_unverified_target_is_refused(self, manager, unverified_user):
        project = ProjectFactory(owner=manager)

        assert policy.can_assign_project(refetch(manager), project, unverified_user) is False

    def test_rule_3_deactivated_target_is_refused(self, manager, employee):
        project = ProjectFactory(owner=manager)
        employee.is_active = False

        assert policy.can_assign_project(refetch(manager), project, employee) is False

    def test_rule_4_manager_cannot_put_another_manager_on_a_project(self, manager):
        """Who reviews whom is an administrator's decision."""
        project = ProjectFactory(owner=manager)

        assert policy.can_assign_project(refetch(manager), project, ManagerFactory()) is False

    def test_rule_4_administrator_may_assign_a_manager(self, administrator, manager):
        project = ProjectFactory(owner=manager)

        assert policy.can_assign_project(refetch(administrator), project, ManagerFactory()) is True

    def test_without_a_target_it_answers_the_actor_question_only(self, manager):
        project = ProjectFactory(owner=manager)

        assert policy.can_assign_project(refetch(manager), project) is True

    def test_unassign_requires_permission_and_ownership(self, manager, employee):
        project = ProjectFactory(owner=manager)

        assert policy.can_unassign_project(refetch(manager), project) is True
        assert policy.can_unassign_project(refetch(employee), project) is False


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


class TestCanViewTask:
    def test_project_membership_does_not_reveal_tasks(self, employee):
        """Deliberate: visibility is per-task, not per-project."""
        project = ProjectFactory()
        assign_to_project(employee, project)
        task = TaskFactory(project=project)

        assert policy.can_view_task(refetch(employee), task) is False

    def test_assigned_employee_can_view(self, employee):
        task = TaskFactory()
        assign_to_task(employee, task)

        assert policy.can_view_task(refetch(employee), task) is True

    def test_project_owner_can_view(self, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))

        assert policy.can_view_task(refetch(manager), task) is True

    def test_administrator_can_view_any_task(self, administrator):
        assert policy.can_view_task(refetch(administrator), TaskFactory()) is True

    def test_manager_can_view_a_direct_reports_task(self, manager):
        report = UserFactory(manager=manager)
        task = TaskFactory()
        assign_to_task(report, task)

        assert policy.can_view_task(refetch(manager), task) is True

    def test_manager_cannot_view_an_unrelated_task(self, manager):
        task = TaskFactory()
        assign_to_task(UserFactory(), task)

        assert policy.can_view_task(refetch(manager), task) is False

    def test_none_task_is_rejected(self, administrator):
        assert policy.can_view_task(administrator, None) is False


class TestTaskMutation:
    def test_create_requires_managing_the_project(self, manager, employee):
        project = ProjectFactory(owner=manager)

        assert policy.can_create_task(refetch(manager), project) is True
        assert policy.can_create_task(refetch(employee), project) is False
        assert policy.can_create_task(refetch(ManagerFactory()), project) is False

    def test_edit_requires_managing_the_project(self, manager, employee):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        assign_to_task(employee, task)

        assert policy.can_edit_task(refetch(manager), task) is True
        # Being assigned the work does not mean owning its definition.
        assert policy.can_edit_task(refetch(employee), task) is False


class TestCanAssignTask:
    def test_the_membership_invariant(self, manager, employee):
        """THE rule: a task cannot smuggle someone onto a project.

        If this ever returns True for a non-member, every visibility guarantee
        in §6.1 becomes bypassable in a single step.
        """
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)

        assert policy.can_assign_task(refetch(manager), task, employee) is False

        assign_to_project(employee, project)

        assert policy.can_assign_task(refetch(manager), task, employee) is True

    def test_unassigning_from_the_project_revokes_task_assignability(self, manager, employee):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        assignment = assign_to_project(employee, project)
        assignment.unassign()

        assert policy.can_assign_task(refetch(manager), task, employee) is False

    def test_rule_1_non_owner_cannot_assign(self, employee):
        task = TaskFactory()
        assign_to_project(employee, task.project)

        assert policy.can_assign_task(refetch(ManagerFactory()), task, employee) is False
        assert policy.can_assign_task(refetch(employee), task, employee) is False

    @pytest.mark.parametrize("status", [TaskStatus.DONE, TaskStatus.CANCELLED])
    def test_rule_3_closed_tasks_take_no_assignment(self, manager, employee, status):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project, status=status)
        assign_to_project(employee, project)

        assert policy.can_assign_task(refetch(manager), task, employee) is False

    def test_unverified_target_is_refused(self, manager, unverified_user):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        assign_to_project(unverified_user, project)

        assert policy.can_assign_task(refetch(manager), task, unverified_user) is False

    def test_without_a_target_it_answers_the_actor_question_only(self, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))

        assert policy.can_assign_task(refetch(manager), task) is True


class TestTaskStatusChanges:
    def test_assignee_may_move_their_own_task(self, employee):
        task = TaskFactory()
        assign_to_task(employee, task)

        assert policy.can_change_task_status(refetch(employee), task) is True

    def test_unassigned_employee_may_not(self, employee):
        assert policy.can_change_task_status(refetch(employee), TaskFactory()) is False

    def test_project_owner_may(self, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))

        assert policy.can_change_task_status(refetch(manager), task) is True

    @pytest.mark.parametrize("status", [TaskStatus.DONE, TaskStatus.CANCELLED])
    def test_closed_tasks_are_frozen(self, manager, status):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=status)

        assert policy.can_change_task_status(refetch(manager), task) is False

    def test_none_task_is_rejected(self, employee):
        assert policy.can_change_task_status(employee, None) is False

    def test_reopen_requires_a_closed_task_and_ownership(self, manager, employee):
        project = ProjectFactory(owner=manager)
        done = TaskFactory(project=project, status=TaskStatus.DONE)
        open_task = TaskFactory(project=project, status=TaskStatus.TODO)

        assert policy.can_reopen_task(refetch(manager), done) is True
        assert policy.can_reopen_task(refetch(manager), open_task) is False
        assert policy.can_reopen_task(refetch(employee), done) is False


# ---------------------------------------------------------------------------
# Updates
# ---------------------------------------------------------------------------


class TestCanCreateUpdate:
    def test_assigned_employee_may_post(self, employee):
        task = TaskFactory()
        assign_to_task(employee, task)

        assert policy.can_create_update(refetch(employee), task) is True

    def test_project_membership_alone_is_not_enough(self, employee):
        task = TaskFactory()
        assign_to_project(employee, task.project)

        assert policy.can_create_update(refetch(employee), task) is False

    def test_cancelled_task_accepts_no_updates(self, employee):
        task = TaskFactory(status=TaskStatus.CANCELLED)
        assign_to_task(employee, task)

        assert policy.can_create_update(refetch(employee), task) is False

    def test_done_task_still_accepts_an_update(self, employee):
        """Finishing work does not erase the need to write up what was done."""
        task = TaskFactory(status=TaskStatus.DONE)
        assign_to_task(employee, task)

        assert policy.can_create_update(refetch(employee), task) is True

    def test_a_deactivated_assignee_cannot_post(self, employee):
        """Every role holds add_taskupdate, so only _active() stops this path.

        Matters in practice: an employee who is deactivated mid-sprint keeps
        their task assignment rows, and must still be unable to write to them.
        """
        task = TaskFactory()
        assign_to_task(employee, task)
        stale = refetch(employee)
        stale.is_active = False

        assert policy.can_create_update(stale, task) is False


class TestCanViewUpdate:
    def test_author_can_view_their_own(self, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        update = TaskUpdateFactory(task=task, author=employee)

        assert policy.can_view_update(refetch(employee), update) is True

    def test_project_owner_can_view(self, manager, employee):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        assign_to_task(employee, task)
        update = TaskUpdateFactory(task=task, author=employee)

        assert policy.can_view_update(refetch(manager), update) is True

    def test_stranger_cannot_view(self, employee):
        update = TaskUpdateFactory()

        assert policy.can_view_update(refetch(employee), update) is False

    def test_administrator_can_view_any_update(self, administrator):
        assert policy.can_view_update(refetch(administrator), TaskUpdateFactory()) is True

    def test_none_update_is_rejected(self, administrator):
        assert policy.can_view_update(administrator, None) is False


class TestCanEditUpdate:
    def test_author_may_edit_their_draft(self, employee):
        update = TaskUpdateFactory(author=employee, status=UpdateStatus.DRAFT)

        assert policy.can_edit_update(refetch(employee), update) is True

    @pytest.mark.parametrize(
        "status",
        [UpdateStatus.SUBMITTED, UpdateStatus.APPROVED, UpdateStatus.CHANGES_REQUESTED],
    )
    def test_submitted_updates_are_append_only(self, employee, status):
        """Corrections are new updates. History is not editable."""
        update = TaskUpdateFactory(author=employee, status=status)

        assert policy.can_edit_update(refetch(employee), update) is False

    def test_a_manager_cannot_edit_someone_elses_draft(self, manager, employee):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        update = TaskUpdateFactory(task=task, author=employee, status=UpdateStatus.DRAFT)

        assert policy.can_edit_update(refetch(manager), update) is False

    def test_none_update_is_rejected(self, employee):
        assert policy.can_edit_update(employee, None) is False


class TestCanReviewUpdate:
    def test_project_owner_can_review_a_submission(self, manager, employee):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        assign_to_task(employee, task)
        update = TaskUpdateFactory(task=task, author=employee, status=UpdateStatus.SUBMITTED)

        assert policy.can_review_update(refetch(manager), update) is True

    def test_nobody_reviews_their_own_work(self, manager):
        """Including managers, who both author and review."""
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        update = TaskUpdateFactory(task=task, author=manager, status=UpdateStatus.SUBMITTED)

        assert policy.can_review_update(refetch(manager), update) is False

    @pytest.mark.parametrize(
        "status",
        [UpdateStatus.DRAFT, UpdateStatus.APPROVED, UpdateStatus.CHANGES_REQUESTED],
    )
    def test_only_submitted_updates_are_reviewable(self, manager, employee, status):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        update = TaskUpdateFactory(task=task, author=employee, status=status)

        assert policy.can_review_update(refetch(manager), update) is False

    def test_a_manager_of_another_project_cannot_review(self, employee):
        update = TaskUpdateFactory(author=employee, status=UpdateStatus.SUBMITTED)

        assert policy.can_review_update(refetch(ManagerFactory()), update) is False

    def test_employees_cannot_review(self, employee):
        update = TaskUpdateFactory(status=UpdateStatus.SUBMITTED)

        assert policy.can_review_update(refetch(employee), update) is False

    def test_export_requires_the_permission(self, manager, employee):
        assert policy.can_export_updates(refetch(manager)) is True
        assert policy.can_export_updates(refetch(employee)) is False


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


class TestUserPolicies:
    def test_only_administrators_manage_roles(self, employee, manager, administrator):
        assert policy.can_manage_roles(refetch(administrator)) is True
        assert policy.can_manage_roles(refetch(manager)) is False
        assert policy.can_manage_roles(refetch(employee)) is False

    def test_nobody_changes_their_own_role(self, administrator):
        """Self-promotion is how a compromised session becomes permanent."""
        assert policy.can_manage_roles(refetch(administrator), administrator) is False

    def test_administrator_can_change_someone_elses_role(self, administrator, employee):
        assert policy.can_manage_roles(refetch(administrator), employee) is True

    def test_deactivation_is_administrator_only_and_not_self(
        self, administrator, employee, manager
    ):
        assert policy.can_deactivate_user(refetch(administrator), employee) is True
        assert policy.can_deactivate_user(refetch(administrator), administrator) is False
        assert policy.can_deactivate_user(refetch(manager), employee) is False

    def test_audit_log_is_administrator_only(self, employee, manager, administrator):
        assert policy.can_view_audit_log(refetch(administrator)) is True
        assert policy.can_view_audit_log(refetch(manager)) is False
        assert policy.can_view_audit_log(refetch(employee)) is False

    def test_directory_is_visible_to_managers_and_administrators(
        self, employee, manager, administrator
    ):
        """Without it, open registration silently fails (§6.1)."""
        assert policy.can_view_employee_directory(refetch(manager)) is True
        assert policy.can_view_employee_directory(refetch(administrator)) is True
        assert policy.can_view_employee_directory(refetch(employee)) is False


# ---------------------------------------------------------------------------
# The matrix
# ---------------------------------------------------------------------------

VIEW_POLICIES = [
    "can_create_project",
    "can_export_updates",
    "can_manage_roles",
    "can_view_audit_log",
    "can_view_employee_directory",
    "can_view_users",
    "can_create_user",
    "can_set_project_owner",
]

_MANAGER_ACTOR_POLICIES = {
    "can_create_project",
    "can_export_updates",
    "can_view_employee_directory",
}

#: role -> the actor-only policies it should satisfy. Anything absent is denied.
EXPECTED = {
    Role.EMPLOYEE: set(),
    Role.MANAGER: _MANAGER_ACTOR_POLICIES,
    # A manager's set plus handing projects over — and nothing under people
    # management: directors arrange work, administrators provision accounts.
    Role.DIRECTOR: _MANAGER_ACTOR_POLICIES | {"can_set_project_owner"},
    Role.ADMIN: set(VIEW_POLICIES),
}


@pytest.mark.parametrize("policy_name", VIEW_POLICIES)
@pytest.mark.parametrize("role", list(Role))
def test_actor_policy_matrix(policy_name, role):
    """Every (role x policy) pair, asserted explicitly.

    Catches the regression where a new permission is added to roles.py and
    quietly granted to a role that should not have it.
    """
    factories = {
        Role.EMPLOYEE: UserFactory,
        Role.MANAGER: ManagerFactory,
        Role.DIRECTOR: DirectorFactory,
        Role.ADMIN: AdminFactory,
    }
    user = refetch(factories[role]())

    expected = policy_name in EXPECTED[role]

    assert getattr(policy, policy_name)(user) is expected
