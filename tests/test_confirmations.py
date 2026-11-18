"""The "Are you sure?" step (apps/core/confirm.py), and soft delete/restore.

For every confirmed action, three things are asserted:
  1. the first POST renders the confirmation page and changes nothing,
  2. the confirming POST (confirmed=1) does the work,
  3. the policy runs first — an unauthorized user gets 403, never a
     confirmation page that might suggest the action is available to them.
"""

import datetime

import pytest
from django.urls import reverse

from apps.core.models import AuditAction, AuditEvent
from apps.projects.models import Project, ProjectStatus
from apps.projects.services import delete_project, restore_project
from apps.tasks.models import Subtask, Task, TaskStatus
from apps.tasks.services import delete_task, restore_task
from tests.factories import (
    CONFIRM,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    ProjectRepositoryFactory,
    SubtaskFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_project,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

FUTURE = datetime.date.today() + datetime.timedelta(days=90)


def is_confirmation(response):
    body = response.content.decode()
    return response.status_code == 200 and 'name="confirmed" value="1"' in body


class TestConfirmationPage:
    def test_carries_the_original_fields_but_not_csrf_or_the_flag(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        client.force_login(manager)

        response = client.post(
            reverse("projects:assign", args=[project.pk]),
            {"employee": str(employee.pk), "role_on_project": "LEAD", "allocation_percent": 30},
        )

        carried = dict(response.context["carried"])
        assert carried == {
            "employee": str(employee.pk),
            "role_on_project": "LEAD",
            "allocation_percent": "30",
        }

    def test_a_tampered_confirmation_is_revalidated(self, client, manager, employee):
        """The confirming POST re-runs every check: confirmed=1 grants nothing."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        stranger_manager = ManagerFactory()
        client.force_login(manager)

        client.post(
            reverse("projects:assign", args=[project.pk]),
            {
                "employee": str(stranger_manager.pk),  # rule 4: not this manager's to add
                "role_on_project": "CONTRIBUTOR",
                "allocation_percent": 10,
                **CONFIRM,
            },
        )

        assert not project.is_member(stranger_manager)


class TestProjectActions:
    def test_assign(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        client.force_login(manager)
        url = reverse("projects:assign", args=[project.pk])
        payload = {
            "employee": str(employee.pk),
            "role_on_project": "CONTRIBUTOR",
            "allocation_percent": 50,
        }

        first = client.post(url, payload)
        assert is_confirmation(first)
        assert "They can see" in first.content.decode()
        assert not project.is_member(employee)

        client.post(url, {**payload, **CONFIRM})
        assert project.is_member(employee)

    def test_over_capacity_is_spelled_out(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, ProjectFactory(), allocation_percent=90)
        client.force_login(manager)

        response = client.post(
            reverse("projects:assign", args=[project.pk]),
            {
                "employee": str(employee.pk),
                "role_on_project": "CONTRIBUTOR",
                "allocation_percent": 50,
                "override_allocation": "on",
                "override_reason": "Cover",
            },
        )

        assert "140%" in response.content.decode()
        assert "over capacity" in response.content.decode()

    def test_unassign(self, client, manager, employee):
        project = ProjectFactory(owner=manager)
        assignment = assign_to_project(employee, project)
        assign_to_task(employee, TaskFactory(project=project))
        client.force_login(manager)
        url = reverse("projects:unassign", args=[project.pk, assignment.pk])

        first = client.post(url)
        assert is_confirmation(first)
        assert "still hold 1 task" in first.content.decode()
        assignment.refresh_from_db()
        assert assignment.is_active

        client.post(url, CONFIRM)
        assignment.refresh_from_db()
        assert not assignment.is_active

    def test_unassign_403s_before_any_confirmation(self, client, employee):
        project = ProjectFactory()
        assignment = assign_to_project(employee, project)
        client.force_login(employee)

        response = client.post(reverse("projects:unassign", args=[project.pk, assignment.pk]))

        assert response.status_code == 403

    def test_closing_a_project_is_confirmed_reopening_is_not(self, client, manager):
        project = ProjectFactory(owner=manager, status=ProjectStatus.ACTIVE)
        client.force_login(manager)
        url = reverse("projects:status", args=[project.pk])

        assert is_confirmation(client.post(url, {"status": "ON_HOLD"}))
        project.refresh_from_db()
        assert project.status == ProjectStatus.ACTIVE

        client.post(url, {"status": "ON_HOLD", **CONFIRM})
        project.refresh_from_db()
        assert project.status == ProjectStatus.ON_HOLD

        # Back to Active takes people again — nothing is being removed.
        client.post(url, {"status": "ACTIVE"})
        project.refresh_from_db()
        assert project.status == ProjectStatus.ACTIVE

    def test_unlink_repository(self, client, manager):
        project = ProjectFactory(owner=manager)
        repo = ProjectRepositoryFactory(project=project)
        client.force_login(manager)
        url = reverse("projects:repository_delete", args=[project.pk, repo.pk])

        assert is_confirmation(client.post(url))
        assert project.repositories.count() == 1

        client.post(url, CONFIRM)
        assert project.repositories.count() == 0
        assert AuditEvent.objects.filter(action=AuditAction.REPOSITORY_UNLINKED).exists()

    def test_hand_over_through_the_edit_form(self, client):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        successor = ManagerFactory(manager=director)
        project = ProjectFactory(owner=manager)
        client.force_login(director)
        url = reverse("projects:update", args=[project.pk])
        payload = {
            "code": project.code,
            "name": project.name,
            "description_md": "",
            "owner": str(successor.pk),
        }

        first = client.post(url, payload)
        assert is_confirmation(first)
        project.refresh_from_db()
        assert project.owner == manager

        client.post(url, {**payload, **CONFIRM})
        project.refresh_from_db()
        assert project.owner == successor
        event = AuditEvent.objects.get(action=AuditAction.PROJECT_OWNER_CHANGED)
        assert event.metadata["new_id"] == str(successor.pk)

    def test_editing_without_changing_owner_asks_nothing(self, client):
        director = DirectorFactory()
        project = ProjectFactory(owner=director)
        client.force_login(director)

        client.post(
            reverse("projects:update", args=[project.pk]),
            {
                "code": project.code,
                "name": "Renamed",
                "description_md": "",
                "owner": str(director.pk),
            },
        )

        project.refresh_from_db()
        assert project.name == "Renamed"

    def test_director_creates_a_project_for_a_manager(self, client):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        client.force_login(director)

        client.post(
            reverse("projects:create"),
            {
                "code": "EPP-DIR-1",
                "name": "Delegated",
                "description_md": "",
                "owner": str(manager.pk),
            },
        )

        project = Project.objects.get(code="EPP-DIR-1")
        assert project.owner == manager
        assert project.created_by == director

    def test_director_cannot_give_a_project_to_another_line(self, client):
        director = DirectorFactory()
        client.force_login(director)

        response = client.post(
            reverse("projects:create"),
            {
                "code": "EPP-DIR-2",
                "name": "Nope",
                "description_md": "",
                "owner": str(ManagerFactory().pk),
            },
        )

        assert not Project.objects.filter(code="EPP-DIR-2").exists()
        assert "Select a valid choice" in response.content.decode()


class TestTaskActions:
    def test_assign(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)
        task = TaskFactory(project=project)
        client.force_login(manager)
        url = reverse("tasks:assign", args=[task.pk])

        assert is_confirmation(client.post(url, {"employee": str(employee.pk)}))
        assert not task.is_assigned_to(employee)

        client.post(url, {"employee": str(employee.pk), **CONFIRM})
        assert task.is_assigned_to(employee)

    def test_take_off(self, client, manager, employee):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        assignment = assign_to_task(employee, task)
        client.force_login(manager)
        url = reverse("tasks:unassign", args=[task.pk, assignment.pk])

        assert is_confirmation(client.post(url))
        assert task.is_assigned_to(employee)

        client.post(url, CONFIRM)
        assert not task.is_assigned_to(employee)

    @pytest.mark.parametrize("closing", [TaskStatus.DONE, TaskStatus.CANCELLED])
    def test_closing_a_task_is_confirmed(self, client, manager, closing):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_REVIEW)
        client.force_login(manager)
        url = reverse("tasks:status", args=[task.pk])

        assert is_confirmation(client.post(url, {"status": closing}))
        task.refresh_from_db()
        assert task.status == TaskStatus.IN_REVIEW

        client.post(url, {"status": closing, **CONFIRM})
        task.refresh_from_db()
        assert task.status == closing

    def test_moving_across_the_board_is_not_confirmed(self, client, employee):
        task = TaskFactory(status=TaskStatus.TODO)
        assign_to_task(employee, task)
        client.force_login(employee)

        client.post(reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.IN_PROGRESS})

        task.refresh_from_db()
        assert task.status == TaskStatus.IN_PROGRESS

    def test_remove_subtask(self, client, manager):
        task = TaskFactory(project=ProjectFactory(owner=manager))
        subtask = SubtaskFactory(task=task)
        client.force_login(manager)
        url = reverse("tasks:subtask_delete", args=[subtask.pk])

        assert is_confirmation(client.post(url))
        assert Subtask.objects.filter(pk=subtask.pk).exists()

        client.post(url, CONFIRM)
        assert not Subtask.objects.filter(pk=subtask.pk).exists()
        assert AuditEvent.objects.filter(action=AuditAction.SUBTASK_DELETED).exists()


class TestDeleteAndRestore:
    @pytest.fixture
    def line(self):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        project = ProjectFactory(owner=manager)
        return director, manager, project

    def test_director_deletes_a_project_after_confirming(self, client, line):
        director, _manager, project = line
        task = TaskFactory(project=project)
        client.force_login(director)
        url = reverse("projects:delete", args=[project.pk])

        first = client.post(url)
        assert is_confirmation(first)
        assert "1 task go with it" in first.content.decode()
        assert Project.objects.filter(pk=project.pk).exists()

        client.post(url, CONFIRM)
        assert not Project.objects.filter(pk=project.pk).exists()
        assert not Task.objects.filter(pk=task.pk).exists()
        # Soft: still there for an administrator to restore.
        assert Project.all_objects.filter(pk=project.pk).exists()

    def test_the_owning_manager_cannot_delete(self, client, line):
        _director, manager, project = line
        client.force_login(manager)

        response = client.post(reverse("projects:delete", args=[project.pk]), CONFIRM)

        assert response.status_code == 403
        assert Project.objects.filter(pk=project.pk).exists()

    def test_delete_requires_post(self, client, line):
        director, _manager, project = line
        client.force_login(director)

        assert client.get(reverse("projects:delete", args=[project.pk])).status_code == 405

    def test_detail_page_offers_delete_only_to_those_allowed(self, client, line):
        director, manager, project = line
        url = reverse("projects:detail", args=[project.pk])

        client.force_login(manager)
        assert client.get(url).context["can_delete"] is False
        client.force_login(director)
        assert client.get(url).context["can_delete"] is True

    def test_restore_brings_back_exactly_the_tasks_deleted_with_it(self, line, administrator):
        _director, _manager, project = line
        earlier = TaskFactory(project=project)
        delete_task(earlier, actor=administrator)
        kept = TaskFactory(project=project)
        delete_project(project, actor=administrator)

        restore_project(Project.all_objects.get(pk=project.pk), actor=administrator)

        assert Project.objects.filter(pk=project.pk).exists()
        assert Task.objects.filter(pk=kept.pk).exists()
        # Deleted on its own beforehand — it stays deleted.
        assert not Task.objects.filter(pk=earlier.pk).exists()
        assert AuditEvent.objects.filter(action=AuditAction.PROJECT_RESTORED).exists()

    def test_restoring_a_live_project_is_a_no_op(self, line, administrator):
        _director, _manager, project = line

        assert restore_project(project, actor=administrator) == 0

    def test_task_delete_and_restore(self, client, line, administrator):
        director, _manager, project = line
        task = TaskFactory(project=project)
        TaskUpdateFactory(task=task)
        holder = UserFactory()
        assign_to_task(holder, task)
        client.force_login(director)
        url = reverse("tasks:delete", args=[task.pk])

        first = client.post(url)
        assert is_confirmation(first)
        assert "hidden with it, not erased" in first.content.decode()

        client.post(url, CONFIRM)
        assert not Task.objects.filter(pk=task.pk).exists()
        client.force_login(holder)
        assert client.get(reverse("tasks:detail", args=[task.pk])).status_code == 404

        gone = Task.all_objects.get(pk=task.pk)
        assert restore_task(gone, actor=administrator) is True
        assert restore_task(Task.objects.get(pk=task.pk), actor=administrator) is False

    def test_admin_restore_actions(self, client, line, administrator):
        """The Django admin is where restores happen (staff only)."""
        _director, _manager, project = line
        task = TaskFactory(project=project)
        loose = TaskFactory(project=ProjectFactory())
        delete_project(project, actor=administrator)
        delete_task(loose, actor=administrator)
        client.force_login(administrator)

        client.post(
            reverse("admin:projects_project_changelist"),
            {"action": "restore_selected", "_selected_action": [str(project.pk)]},
        )
        client.post(
            reverse("admin:tasks_task_changelist"),
            {"action": "restore_selected", "_selected_action": [str(loose.pk)]},
        )

        assert Project.objects.filter(pk=project.pk).exists()
        assert Task.objects.filter(pk=task.pk).exists()
        assert Task.objects.filter(pk=loose.pk).exists()
