"""Queryset narrowing — layer 2 of enforcement.

`visible_to()` is what every list view uses instead of `.all()`. The policy
functions guard single objects; these guard collections, where a leak shows up
as extra rows or a wrong count rather than as an error.

The two layers must agree. `test_narrowing_agrees_with_the_policy` asserts that
directly, since a drift between them is exactly the bug neither layer's own
tests would catch.
"""

import pytest

from apps.core import policy
from apps.projects.models import Project
from apps.tasks.models import Task, TaskUpdate, UpdateStatus
from tests.factories import (
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_project,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


class TestZeroDefaultAccess:
    """A fresh account sees nothing. The core promise of §6.1."""

    def test_new_employee_sees_no_projects(self, employee):
        ProjectFactory()
        ProjectFactory()

        assert Project.objects.visible_to(employee).count() == 0

    def test_new_employee_sees_no_tasks(self, employee):
        TaskFactory()
        TaskFactory()

        assert Task.objects.visible_to(employee).count() == 0

    def test_new_employee_sees_no_updates(self, employee):
        TaskUpdateFactory()

        assert TaskUpdate.objects.visible_to(employee).count() == 0

    def test_anonymous_sees_nothing(self):
        from django.contrib.auth.models import AnonymousUser

        ProjectFactory()

        assert Project.objects.visible_to(AnonymousUser()).count() == 0
        assert Task.objects.visible_to(AnonymousUser()).count() == 0
        assert TaskUpdate.objects.visible_to(AnonymousUser()).count() == 0


class TestProjectVisibility:
    def test_assignment_is_what_grants_visibility(self, employee):
        project = ProjectFactory()
        ProjectFactory()  # noise

        assign_to_project(employee, project)

        assert list(Project.objects.visible_to(employee)) == [project]

    def test_unassignment_removes_it_again(self, employee):
        project = ProjectFactory()
        assignment = assign_to_project(employee, project)

        assignment.unassign()

        assert Project.objects.visible_to(employee).count() == 0

    def test_manager_sees_own_and_reports_projects_only(self):
        manager = ManagerFactory()
        junior = ManagerFactory(manager=manager)
        mine = ProjectFactory(owner=manager)
        theirs = ProjectFactory(owner=junior)
        unrelated = ProjectFactory()

        visible = set(Project.objects.visible_to(manager))

        assert visible == {mine, theirs}
        assert unrelated not in visible

    def test_administrator_sees_everything(self, administrator):
        ProjectFactory()
        ProjectFactory()

        assert Project.objects.visible_to(administrator).count() == 2

    def test_soft_deleted_projects_are_hidden_from_everyone(self, administrator):
        project = ProjectFactory()
        project.delete()

        assert Project.objects.visible_to(administrator).count() == 0
        assert Project.all_objects.count() == 1

    def test_no_duplicate_rows_when_owner_is_also_assigned(self, administrator):
        """A user matching several branches of the filter must appear once."""
        manager = ManagerFactory()
        project = ProjectFactory(owner=manager)
        assign_to_project(manager, project)

        assert Project.objects.visible_to(manager).count() == 1


class TestTaskVisibility:
    def test_project_membership_does_not_reveal_tasks(self, employee):
        """Visibility is per-task. Being on the project is not enough."""
        project = ProjectFactory()
        assign_to_project(employee, project)
        TaskFactory(project=project)
        TaskFactory(project=project)

        assert Task.objects.visible_to(employee).count() == 0

    def test_employee_sees_only_their_own_assigned_tasks(self, employee):
        project = ProjectFactory()
        mine = TaskFactory(project=project)
        theirs = TaskFactory(project=project)
        assign_to_task(employee, mine)
        assign_to_task(UserFactory(), theirs)

        assert list(Task.objects.visible_to(employee)) == [mine]

    def test_project_owner_sees_all_tasks_in_their_project(self):
        manager = ManagerFactory()
        project = ProjectFactory(owner=manager)
        TaskFactory(project=project)
        TaskFactory(project=project)
        TaskFactory()  # someone else's project

        assert Task.objects.visible_to(manager).count() == 2

    def test_manager_sees_direct_reports_tasks(self):
        manager = ManagerFactory()
        report = UserFactory(manager=manager)
        task = TaskFactory()
        assign_to_task(report, task)

        assert task in Task.objects.visible_to(manager)

    def test_manager_does_not_see_a_stranger_employees_tasks(self):
        manager = ManagerFactory()
        task = TaskFactory()
        assign_to_task(UserFactory(), task)

        assert Task.objects.visible_to(manager).count() == 0

    def test_administrator_sees_every_task(self, administrator):
        TaskFactory()
        TaskFactory()

        assert Task.objects.visible_to(administrator).count() == 2


class TestUpdateVisibility:
    def test_author_sees_their_own_update(self, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        update = TaskUpdateFactory(task=task, author=employee)

        assert list(TaskUpdate.objects.visible_to(employee)) == [update]

    def test_author_keeps_sight_of_updates_after_being_unassigned(self, employee):
        """Their own words stay readable to them even off the task."""
        task = TaskFactory()
        assignment = assign_to_task(employee, task)
        update = TaskUpdateFactory(task=task, author=employee)
        assignment.unassign()

        assert update in TaskUpdate.objects.visible_to(employee)

    def test_project_owner_sees_updates_on_their_project(self):
        manager = ManagerFactory()
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        update = TaskUpdateFactory(task=task)

        assert update in TaskUpdate.objects.visible_to(manager)

    def test_stranger_employee_sees_nothing(self, employee):
        TaskUpdateFactory()

        assert TaskUpdate.objects.visible_to(employee).count() == 0

    def test_pending_review_filter(self):
        manager = ManagerFactory()
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        submitted = TaskUpdateFactory(task=task, status=UpdateStatus.SUBMITTED)
        TaskUpdateFactory(task=task, status=UpdateStatus.DRAFT)
        TaskUpdateFactory(task=task, status=UpdateStatus.APPROVED)

        queue = TaskUpdate.objects.visible_to(manager).pending_review()

        assert list(queue) == [submitted]


class TestLayersAgree:
    """Narrowing and policy must give the same answer.

    If they drift, a list view shows rows whose detail page 403s, or hides rows
    the user is entitled to. Neither layer's own tests would notice.
    """

    def test_narrowing_agrees_with_the_policy_for_projects(self):
        manager = ManagerFactory()
        junior = ManagerFactory(manager=manager)
        employee = UserFactory()
        projects = [ProjectFactory(owner=manager), ProjectFactory(owner=junior), ProjectFactory()]
        assign_to_project(employee, projects[2])

        for user in (manager, junior, employee):
            fresh = type(user).objects.get(pk=user.pk)
            visible = set(Project.objects.visible_to(fresh))
            allowed = {p for p in projects if policy.can_view_project(fresh, p)}

            assert visible == allowed, f"drift for {fresh.role}"

    def test_narrowing_agrees_with_the_policy_for_tasks(self):
        manager = ManagerFactory()
        employee = UserFactory()
        report = UserFactory(manager=manager)
        tasks = [
            TaskFactory(project=ProjectFactory(owner=manager)),
            TaskFactory(),
            TaskFactory(),
        ]
        assign_to_task(employee, tasks[1])
        assign_to_task(report, tasks[2])

        for user in (manager, employee, report):
            fresh = type(user).objects.get(pk=user.pk)
            visible = set(Task.objects.visible_to(fresh))
            allowed = {t for t in tasks if policy.can_view_task(fresh, t)}

            assert visible == allowed, f"drift for {fresh.email}"
