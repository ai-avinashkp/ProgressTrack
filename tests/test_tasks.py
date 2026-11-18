"""Task views, status transitions, and the seven §7 task assignment checks."""

import datetime

import pytest
from django.urls import reverse

from apps.core.models import AuditAction, AuditEvent
from apps.tasks.forms import TaskAssignmentForm, TaskStatusForm
from apps.tasks.models import Priority, Task, TaskAssignment, TaskStatus
from apps.tasks.services import (
    active_task_count,
    allowed_transitions_for,
    assignable_employees_for_task,
)
from tests.factories import (
    CONFIRM,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    UserFactory,
    assign_to_project,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

FUTURE = datetime.date.today() + datetime.timedelta(days=90)


def bind(task, actor, employee, **overrides):
    payload = {"employee": str(employee.pk)}
    payload.update(overrides)
    return TaskAssignmentForm(payload, task=task, actor=actor)


def busy(employee, count, project=None):
    """Give `employee` `count` tasks in progress, counting against their WIP."""
    project = project or ProjectFactory()
    if not project.is_member(employee):
        assign_to_project(employee, project)
    for _ in range(count):
        task = TaskFactory(project=project, status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)


# ---------------------------------------------------------------------------
# The seven task checks
# ---------------------------------------------------------------------------


class TestTaskAssignmentRules:
    def test_happy_path(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project)

        form = bind(task, manager, employee)

        assert form.is_valid(), form.errors

    def test_rule_1_a_manager_who_does_not_own_the_project_is_refused(self, employee):
        project = ProjectFactory(due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project)

        form = bind(task, ManagerFactory(), employee)

        assert not form.is_valid()

    def test_rule_2_a_non_member_is_not_even_offered(self, manager, employee):
        """THE invariant: a task cannot be used to put someone on a project."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        task = TaskFactory(project=project)

        assert employee not in assignable_employees_for_task(task)

        form = bind(task, manager, employee)
        assert not form.is_valid()
        assert "employee" in form.errors

    def test_rule_2_membership_makes_them_available(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        task = TaskFactory(project=project)

        assign_to_project(employee, project)

        assert employee in assignable_employees_for_task(task)

    def test_rule_2_removal_from_the_project_removes_them_again(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        task = TaskFactory(project=project)
        assignment = assign_to_project(employee, project)

        assignment.unassign()

        assert employee not in assignable_employees_for_task(task)

    @pytest.mark.parametrize("status", [TaskStatus.DONE, TaskStatus.CANCELLED])
    def test_rule_3_a_closed_task_takes_nobody(self, manager, employee, status):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project, status=status)

        form = bind(task, manager, employee)

        assert not form.is_valid()
        assert "Reopen it" in str(form.errors)

    def test_rule_4_task_due_date_cannot_outlast_the_project(self, client, manager):
        project = ProjectFactory(owner=manager, due_date=datetime.date(2026, 6, 1))
        client.force_login(manager)

        response = client.post(
            reverse("tasks:create", args=[project.pk]),
            {"title": "Too late", "priority": "MEDIUM", "due_date": "2026-12-01"},
        )

        assert "cannot outlast its project" in response.content.decode()
        assert not Task.objects.filter(title="Too late").exists()

    def test_rule_5_wip_limit_blocks_assignment(self, manager, employee, settings):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        busy(employee, settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE, project)
        task = TaskFactory(project=project)

        form = bind(task, manager, employee)

        assert not form.is_valid()
        assert "already has 5 task(s) in progress" in str(form.errors)

    def test_rule_5_override_needs_a_reason(self, manager, employee, settings):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        busy(employee, settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE, project)
        task = TaskFactory(project=project)

        form = bind(task, manager, employee, override_wip=True)

        assert not form.is_valid()
        assert "Give a reason" in str(form.errors)

    def test_rule_5_override_with_a_reason_is_accepted(self, manager, employee, settings):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        busy(employee, settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE, project)
        task = TaskFactory(project=project)

        form = bind(task, manager, employee, override_wip=True, override_reason="Urgent hotfix.")

        assert form.is_valid(), form.errors

    def test_rule_5_only_in_progress_work_counts(self, manager, employee):
        """A pile of TODOs is a backlog, not work in progress."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        for _ in range(8):
            assign_to_task(employee, TaskFactory(project=project, status=TaskStatus.TODO))

        assert active_task_count(employee) == 0
        assert bind(task=TaskFactory(project=project), actor=manager, employee=employee).is_valid()

    def test_rule_6_a_current_holder_is_excluded(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        task = TaskFactory(project=project)
        assign_to_task(employee, task)

        assert employee not in assignable_employees_for_task(task)

    @pytest.mark.parametrize("priority", [Priority.HIGH, Priority.URGENT])
    def test_rule_7_high_priority_needs_an_estimate(self, manager, employee, priority):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project, priority=priority, estimated_hours=None)

        form = bind(task, manager, employee)

        assert not form.is_valid()
        assert "need an estimate" in str(form.errors)

    def test_rule_7_an_estimate_unblocks_it(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project, priority=Priority.URGENT, estimated_hours=8)

        assert bind(task, manager, employee).is_valid()

    def test_rule_7_does_not_apply_to_low_priority(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project, priority=Priority.LOW, estimated_hours=None)

        assert bind(task, manager, employee).is_valid()


class TestCandidateOrdering:
    def test_least_loaded_people_come_first(self, manager):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        loaded = UserFactory(full_name="Aaa Loaded")
        free = UserFactory(full_name="Zzz Free")
        assign_to_project(loaded, project)
        assign_to_project(free, project)
        busy(loaded, 2, project)
        task = TaskFactory(project=project)

        listed = list(assignable_employees_for_task(task))

        assert listed.index(free) < listed.index(loaded)


# ---------------------------------------------------------------------------
# Status transitions
# ---------------------------------------------------------------------------


class TestStatusTransitions:
    def test_an_employee_is_never_offered_done(self, employee):
        """Declaring your own work finished is not yours to do."""
        task = TaskFactory(status=TaskStatus.IN_REVIEW)
        assign_to_task(employee, task)

        assert TaskStatus.DONE not in allowed_transitions_for(task, employee)

    def test_an_employee_is_never_offered_cancelled(self, employee):
        task = TaskFactory(status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)

        assert TaskStatus.CANCELLED not in allowed_transitions_for(task, employee)

    def test_a_manager_may_mark_done_from_in_review(self, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_REVIEW)

        assert TaskStatus.DONE in allowed_transitions_for(task, manager)

    def test_done_is_not_reachable_directly_from_todo(self, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.TODO)

        assert TaskStatus.DONE not in allowed_transitions_for(task, manager)

    def test_a_closed_task_has_no_transitions(self, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.DONE)

        assert allowed_transitions_for(task, manager) == set()

    def test_the_form_rejects_a_status_it_never_offered(self, employee):
        """Posted directly, bypassing the rendered choices."""
        task = TaskFactory(status=TaskStatus.IN_REVIEW)
        assign_to_task(employee, task)

        form = TaskStatusForm({"status": TaskStatus.DONE}, task=task, user=employee)

        assert not form.is_valid()

    def test_employee_can_move_their_task_to_in_review(self, client, employee):
        task = TaskFactory(status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)
        client.force_login(employee)

        client.post(reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.IN_REVIEW})

        task.refresh_from_db()
        assert task.status == TaskStatus.IN_REVIEW

    def test_employee_cannot_post_done_through_the_view(self, client, employee):
        task = TaskFactory(status=TaskStatus.IN_REVIEW)
        assign_to_task(employee, task)
        client.force_login(employee)

        client.post(reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.DONE})

        task.refresh_from_db()
        assert task.status == TaskStatus.IN_REVIEW

    def test_an_unassigned_employee_gets_403(self, client, employee):
        task = TaskFactory(status=TaskStatus.IN_PROGRESS)
        client.force_login(employee)

        response = client.post(
            reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.BLOCKED}
        )

        assert response.status_code == 403

    def test_a_status_change_is_audited(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.TODO)
        client.force_login(manager)

        client.post(reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.IN_PROGRESS})

        event = AuditEvent.objects.get(action=AuditAction.TASK_STATUS_CHANGED)
        assert event.metadata["previous"] == "To do"
        assert event.metadata["new"] == "In progress"


class TestReopen:
    def test_a_manager_can_reopen_a_done_task(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.DONE)
        client.force_login(manager)

        client.post(reverse("tasks:reopen", args=[task.pk]), {"reason": "Regression found."})

        task.refresh_from_db()
        assert task.status == TaskStatus.IN_PROGRESS

    def test_reopening_records_the_reason(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.DONE)
        client.force_login(manager)

        client.post(reverse("tasks:reopen", args=[task.pk]), {"reason": "Regression found."})

        event = AuditEvent.objects.get(action=AuditAction.TASK_REOPENED)
        assert event.metadata["reason"] == "Regression found."
        assert event.metadata["previous"] == "Done"

    def test_a_reason_is_required(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.DONE)
        client.force_login(manager)

        client.post(reverse("tasks:reopen", args=[task.pk]), {"reason": ""})

        task.refresh_from_db()
        assert task.status == TaskStatus.DONE

    def test_an_open_task_cannot_be_reopened(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.TODO)
        client.force_login(manager)

        assert client.get(reverse("tasks:reopen", args=[task.pk])).status_code == 403

    def test_an_employee_cannot_reopen(self, client, employee):
        task = TaskFactory(status=TaskStatus.DONE)
        assign_to_task(employee, task)
        client.force_login(employee)

        assert client.get(reverse("tasks:reopen", args=[task.pk])).status_code == 403


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


class TestMyTasks:
    def test_requires_login(self, client):
        assert client.get(reverse("tasks:mine")).status_code == 302

    def test_a_new_employee_sees_an_explained_empty_board(self, client, employee):
        TaskFactory()
        client.force_login(employee)

        body = client.get(reverse("tasks:mine")).content.decode()

        assert "No tasks assigned to you" in body
        assert "per task" in body

    def test_project_membership_alone_shows_nothing(self, client, employee):
        project = ProjectFactory()
        assign_to_project(employee, project)
        TaskFactory(project=project, title="Not Mine At All")
        client.force_login(employee)

        body = client.get(reverse("tasks:mine")).content.decode()

        assert "Not Mine At All" not in body

    def test_assigned_tasks_appear(self, client, employee):
        task = TaskFactory(title="Definitely Mine", status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)
        client.force_login(employee)

        body = client.get(reverse("tasks:mine")).content.decode()

        assert "Definitely Mine" in body

    def test_closed_tasks_are_hidden_by_default(self, client, employee):
        done = TaskFactory(title="Finished Work", status=TaskStatus.DONE)
        assign_to_task(employee, done)
        client.force_login(employee)

        assert "Finished Work" not in client.get(reverse("tasks:mine")).content.decode()

    def test_closed_tasks_appear_when_asked_for(self, client, employee):
        done = TaskFactory(title="Finished Work", status=TaskStatus.DONE)
        assign_to_task(employee, done)
        client.force_login(employee)

        body = client.get(reverse("tasks:mine"), {"show_closed": "on"}).content.decode()

        assert "Finished Work" in body

    def test_the_wip_counter_reflects_reality(self, client, employee):
        busy(employee, 2)
        client.force_login(employee)

        assert client.get(reverse("tasks:mine")).context["wip"] == 2


class TestTaskDetail:
    def test_an_unassigned_employee_gets_403(self, client, employee):
        task = TaskFactory()
        client.force_login(employee)

        assert client.get(reverse("tasks:detail", args=[task.pk])).status_code == 403

    def test_project_membership_does_not_open_the_task(self, client, employee):
        task = TaskFactory()
        assign_to_project(employee, task.project)
        client.force_login(employee)

        assert client.get(reverse("tasks:detail", args=[task.pk])).status_code == 403

    def test_the_assignee_can_open_it(self, client, employee):
        task = TaskFactory()
        assign_to_task(employee, task)
        client.force_login(employee)

        assert client.get(reverse("tasks:detail", args=[task.pk])).status_code == 200

    def test_the_project_owner_can_open_it(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        client.force_login(manager)

        assert client.get(reverse("tasks:detail", args=[task.pk])).status_code == 200

    def test_a_missing_estimate_is_flagged(self, client, manager):
        task = TaskFactory(
            project=ProjectFactory(owner=manager), priority=Priority.URGENT, estimated_hours=None
        )
        client.force_login(manager)

        body = client.get(reverse("tasks:detail", args=[task.pk])).content.decode()

        assert "No estimate set" in body


class TestTaskCreateAndAssignViews:
    def test_an_employee_cannot_create_a_task(self, client, employee):
        project = ProjectFactory()
        assign_to_project(employee, project)
        client.force_login(employee)

        assert client.get(reverse("tasks:create", args=[project.pk])).status_code == 403

    def test_a_manager_creates_a_task_on_their_project(self, client, manager):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        client.force_login(manager)

        client.post(
            reverse("tasks:create", args=[project.pk]),
            {"title": "Ship it", "priority": "MEDIUM", "estimated_hours": "4"},
        )

        task = Task.objects.get(title="Ship it")
        assert task.project == project
        assert task.created_by == manager
        assert task.status == TaskStatus.TODO

    def test_creating_high_priority_without_an_estimate_warns_but_saves(self, client, manager):
        """Blocking here would stop a manager drafting work before they've sized it."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        client.force_login(manager)

        response = client.post(
            reverse("tasks:create", args=[project.pk]),
            {"title": "Sizeless", "priority": "HIGH"},
            follow=True,
        )

        assert Task.objects.filter(title="Sizeless").exists()
        assert "need an estimate" in response.content.decode()

    def test_assigning_through_the_view_works(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project)
        client.force_login(manager)

        client.post(
            reverse("tasks:assign", args=[task.pk]), {"employee": str(employee.pk), **CONFIRM}
        )

        assert task.is_assigned_to(employee)

    def test_assignment_is_audited(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project)
        client.force_login(manager)

        client.post(
            reverse("tasks:assign", args=[task.pk]), {"employee": str(employee.pk), **CONFIRM}
        )

        event = AuditEvent.objects.get(action=AuditAction.TASK_ASSIGNED)
        assert event.metadata["employee_id"] == str(employee.pk)
        assert event.metadata["project"] == project.code

    def test_a_wip_override_writes_its_own_audit_entry(self, client, manager, employee, settings):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        busy(employee, settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE, project)
        task = TaskFactory(project=project)
        client.force_login(manager)

        client.post(
            reverse("tasks:assign", args=[task.pk]),
            {
                "employee": str(employee.pk),
                "override_wip": "on",
                "override_reason": "Production incident.",
                **CONFIRM,
            },
        )

        event = AuditEvent.objects.get(action=AuditAction.LIMIT_OVERRIDDEN)
        assert event.metadata["reason"] == "Production incident."
        assert event.metadata["cap"] == settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE

    def test_unassign_is_soft_and_audited(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        task = TaskFactory(project=project)
        assignment = assign_to_task(employee, task)
        client.force_login(manager)

        client.post(reverse("tasks:unassign", args=[task.pk, assignment.pk]), CONFIRM)

        assignment.refresh_from_db()
        assert assignment.unassigned_at is not None
        assert TaskAssignment.objects.filter(pk=assignment.pk).exists()
        assert AuditEvent.objects.filter(action=AuditAction.TASK_UNASSIGNED).exists()

    def test_unassigning_revokes_task_visibility_immediately(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        task = TaskFactory(project=project)
        assignment = assign_to_task(employee, task)
        client.force_login(manager)
        client.post(reverse("tasks:unassign", args=[task.pk, assignment.pk]), CONFIRM)

        client.force_login(employee)

        assert client.get(reverse("tasks:detail", args=[task.pk])).status_code == 403

    def test_unassign_requires_post(self, client, manager, employee):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        assignment = assign_to_task(employee, task)
        client.force_login(manager)

        response = client.get(reverse("tasks:unassign", args=[task.pk, assignment.pk]))

        assert response.status_code == 405

    def test_an_employee_cannot_unassign(self, client, employee):
        task = TaskFactory()
        assignment = assign_to_task(employee, task)
        client.force_login(employee)

        response = client.post(reverse("tasks:unassign", args=[task.pk, assignment.pk]))

        assert response.status_code == 403
        assignment.refresh_from_db()
        assert assignment.is_active
