"""Project views and the seven §7 assignment checks.

Every rule in references/architecture.md §7 gets a rejection test. Rules 1-4 are
also covered as pure predicates in test_policy.py; here they are exercised
through the form, which is where a user actually meets them.
"""

import datetime

import pytest
from django.urls import reverse
from django.utils.timezone import now

from apps.core.models import AuditAction, AuditEvent
from apps.projects.forms import ProjectAssignmentForm
from apps.projects.models import Project, ProjectAssignment, ProjectStatus
from apps.projects.services import assignable_employees, current_allocation
from tests.factories import (
    CONFIRM,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    UnverifiedUserFactory,
    UserFactory,
    assign_to_project,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

FUTURE = datetime.date.today() + datetime.timedelta(days=90)
PAST = datetime.date.today() - datetime.timedelta(days=1)


def assignment_payload(employee, **overrides):
    payload = {
        "employee": str(employee.pk),
        "role_on_project": "CONTRIBUTOR",
        "allocation_percent": 100,
        **CONFIRM,
    }
    payload.update(overrides)
    return payload


def bind(project, actor, employee, **overrides):
    return ProjectAssignmentForm(
        assignment_payload(employee, **overrides), project=project, actor=actor
    )


# ---------------------------------------------------------------------------
# The seven checks
# ---------------------------------------------------------------------------


class TestAssignmentRules:
    def test_happy_path(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)

        form = bind(project, manager, employee)

        assert form.is_valid(), form.errors

    def test_rule_1_a_manager_who_does_not_own_the_project_is_refused(self, employee):
        project = ProjectFactory(due_date=FUTURE)

        form = bind(project, ManagerFactory(), employee)

        assert not form.is_valid()
        assert "not allowed" in str(form.errors)

    def test_rule_2_a_completed_project_takes_nobody(self, manager, employee):
        project = ProjectFactory(owner=manager, status=ProjectStatus.COMPLETED, due_date=FUTURE)

        form = bind(project, manager, employee)

        assert not form.is_valid()
        assert "do not take new assignments" in str(form.errors)

    def test_rule_2_on_hold_takes_nobody(self, manager, employee):
        project = ProjectFactory(owner=manager, status=ProjectStatus.ON_HOLD, due_date=FUTURE)

        assert not bind(project, manager, employee).is_valid()

    def test_rule_3_an_unverified_person_is_not_even_offered(self, manager):
        """Layer 2: the illegal option never renders in the first place."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        pending = UnverifiedUserFactory()

        assert pending not in assignable_employees(project)

        form = bind(project, manager, pending)
        assert not form.is_valid()
        assert "employee" in form.errors

    def test_rule_3_a_deactivated_person_is_not_offered(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        employee.is_active = False
        employee.save(update_fields=["is_active"])

        assert employee not in assignable_employees(project)

    def test_rule_4_a_manager_cannot_be_added_by_another_manager(self, manager):
        """Who reviews whom is an administrator's decision."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        other = ManagerFactory()

        assert other not in assignable_employees(project)

    def test_rule_5_an_existing_member_is_excluded_from_the_dropdown(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, project)

        assert employee not in assignable_employees(project)

    def test_rule_5_a_stale_form_is_rejected_not_accepted(self, manager, employee):
        """Someone else assigned them while this form sat open.

        The field's queryset is re-evaluated on submit, so the now-member is no
        longer a valid choice.
        """
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        form = bind(project, manager, employee)
        assign_to_project(employee, project)

        assert not form.is_valid()
        assert "employee" in form.errors

    def test_rule_5_a_lost_race_is_a_message_not_a_500(
        self, client, manager, employee, monkeypatch
    ):
        """Two managers submitting at once: the DB constraint fires.

        The user's intended outcome did happen, so this reports rather than
        erroring — but it must not be silent either.
        """
        from django.db import IntegrityError

        from apps.projects import views

        project = ProjectFactory(owner=manager, due_date=FUTURE)

        def already_taken(**kwargs):
            raise IntegrityError("unique_active_project_assignment")

        monkeypatch.setattr(views, "assign_employee", already_taken)
        client.force_login(manager)

        response = client.post(
            reverse("projects:assign", args=[project.pk]),
            assignment_payload(employee),
            follow=True,
        )

        assert response.status_code == 200
        assert "already added" in response.content.decode()

    def test_rule_6_over_allocation_is_blocked(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, ProjectFactory(), allocation_percent=80)

        form = bind(project, manager, employee, allocation_percent=50)

        assert not form.is_valid()
        assert "takes them to 130%" in str(form.errors)

    def test_rule_6_allocation_exactly_at_100_is_fine(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, ProjectFactory(), allocation_percent=60)

        form = bind(project, manager, employee, allocation_percent=40)

        assert form.is_valid(), form.errors

    def test_rule_6_override_needs_a_reason(self, manager, employee):
        """An unexplained override produces a worthless audit entry."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, ProjectFactory(), allocation_percent=80)

        form = bind(project, manager, employee, allocation_percent=50, override_allocation=True)

        assert not form.is_valid()
        assert "Give a reason" in str(form.errors)

    def test_rule_6_override_with_a_reason_is_accepted(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, ProjectFactory(), allocation_percent=80)

        form = bind(
            project,
            manager,
            employee,
            allocation_percent=50,
            override_allocation=True,
            override_reason="Short-term crunch, agreed with the employee.",
        )

        assert form.is_valid(), form.errors

    def test_rule_7_a_project_past_its_due_date_takes_nobody(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=PAST)

        form = bind(project, manager, employee)

        assert not form.is_valid()
        assert "Move the due date" in str(form.errors)

    def test_rule_7_no_due_date_is_not_an_obstacle(self, manager, employee):
        project = ProjectFactory(owner=manager, due_date=None)

        assert bind(project, manager, employee).is_valid()


class TestAssignableEmployeesOrdering:
    def test_unassigned_people_are_listed_first(self, manager):
        """Otherwise new registrations sink and never get picked up (§6.1)."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        busy = UserFactory(full_name="Aaa Busy")
        free = UserFactory(full_name="Zzz Free")
        assign_to_project(busy, ProjectFactory())

        listed = list(assignable_employees(project))

        assert listed.index(free) < listed.index(busy)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


class TestProjectViews:
    def test_list_requires_login(self, client):
        response = client.get(reverse("dashboard:home"))

        assert response.status_code == 302

    def test_new_employee_sees_an_explained_empty_list(self, client, employee):
        ProjectFactory()
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert "No projects yet" in body
        assert "only from assignment" in body

    def test_employee_list_shows_only_assigned_projects(self, client, employee):
        mine = ProjectFactory(name="Mine")
        ProjectFactory(name="Theirs")
        assign_to_project(employee, mine)
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert "Mine" in body
        assert "Theirs" not in body

    def test_detail_403s_for_an_unassigned_employee(self, client, employee):
        project = ProjectFactory()
        client.force_login(employee)

        response = client.get(reverse("projects:detail", args=[project.pk]))

        assert response.status_code == 403

    def test_detail_403_is_recorded_in_the_audit_log(self, client, employee):
        project = ProjectFactory()
        client.force_login(employee)

        client.get(reverse("projects:detail", args=[project.pk]))

        assert AuditEvent.objects.filter(action=AuditAction.PERMISSION_DENIED).exists()

    def test_assigned_employee_can_open_the_detail(self, client, employee):
        project = ProjectFactory()
        assign_to_project(employee, project)
        client.force_login(employee)

        assert client.get(reverse("projects:detail", args=[project.pk])).status_code == 200

    def test_detail_hides_tasks_the_employee_is_not_assigned(self, client, employee):
        """Project membership does not reveal the project's other work."""
        project = ProjectFactory()
        assign_to_project(employee, project)
        TaskFactory(project=project, title="Somebody Elses Task")
        client.force_login(employee)

        body = client.get(reverse("projects:detail", args=[project.pk])).content.decode()

        assert "Somebody Elses Task" not in body
        assert "doesn&#x27;t show you its other work" in body or "other work" in body

    def test_detail_shows_a_task_once_it_is_assigned(self, client, employee):
        project = ProjectFactory()
        task = TaskFactory(project=project, title="My Very Own Task")
        assign_to_task(employee, task)
        client.force_login(employee)

        body = client.get(reverse("projects:detail", args=[project.pk])).content.decode()

        assert "My Very Own Task" in body

    def test_employee_cannot_reach_the_create_form(self, client, employee):
        client.force_login(employee)

        assert client.get(reverse("projects:create")).status_code == 403

    def test_manager_can_create_a_project(self, client, manager):
        client.force_login(manager)

        client.post(
            reverse("projects:create"),
            {"code": "epp-2026-999", "name": "New Thing", "description_md": "", "due_date": FUTURE},
        )

        project = Project.objects.get(code="EPP-2026-999")
        assert project.owner == manager
        assert project.created_by == manager

    def test_project_code_is_normalized_to_uppercase(self, client, manager):
        client.force_login(manager)

        client.post(
            reverse("projects:create"),
            {"code": "  epp-lower ", "name": "Case Test", "description_md": ""},
        )

        assert Project.objects.filter(code="EPP-LOWER").exists()

    def test_a_soft_deleted_project_still_holds_its_code(self, client, manager):
        """Reusing it would give two projects one identity in the audit trail."""
        gone = ProjectFactory(owner=manager, code="EPP-TAKEN")
        gone.delete()
        client.force_login(manager)

        client.post(
            reverse("projects:create"),
            {"code": "EPP-TAKEN", "name": "Reuse", "description_md": ""},
        )

        assert Project.all_objects.filter(code="EPP-TAKEN").count() == 1

    def test_a_manager_cannot_edit_someone_elses_project(self, client):
        project = ProjectFactory()
        client.force_login(ManagerFactory())

        assert client.get(reverse("projects:update", args=[project.pk])).status_code == 403

    def test_owner_field_is_hidden_from_managers(self, client, manager):
        """A manager has no business seeing a list of other managers to hand work to."""
        client.force_login(manager)

        form = client.get(reverse("projects:create")).context["form"]

        assert "owner" not in form.fields

    def test_owner_field_is_offered_to_administrators(self, client, administrator):
        client.force_login(administrator)

        form = client.get(reverse("projects:create")).context["form"]

        assert "owner" in form.fields


class TestAssignmentViews:
    def test_manager_can_assign_through_the_view(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        client.force_login(manager)

        client.post(
            reverse("projects:assign", args=[project.pk]),
            assignment_payload(employee, allocation_percent=50),
        )

        assert project.is_member(employee)
        assert current_allocation(employee) == 50

    def test_assignment_is_audited(self, client, manager, employee):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        client.force_login(manager)

        client.post(reverse("projects:assign", args=[project.pk]), assignment_payload(employee))

        event = AuditEvent.objects.get(action=AuditAction.PROJECT_ASSIGNED)
        assert event.actor == manager
        assert event.metadata["employee_id"] == str(employee.pk)

    def test_an_override_writes_its_own_audit_entry(self, client, manager, employee):
        """ "Who approved going over 100%, and why" must be answerable later."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        assign_to_project(employee, ProjectFactory(), allocation_percent=90)
        client.force_login(manager)

        client.post(
            reverse("projects:assign", args=[project.pk]),
            assignment_payload(
                employee,
                allocation_percent=50,
                override_allocation="on",
                override_reason="Covering for someone on leave.",
            ),
        )

        event = AuditEvent.objects.get(action=AuditAction.LIMIT_OVERRIDDEN)
        assert event.metadata["reason"] == "Covering for someone on leave."
        assert event.metadata["total_after"] == 140

    def test_an_employee_cannot_reach_the_assign_view(self, client, employee):
        project = ProjectFactory()
        assign_to_project(employee, project)
        client.force_login(employee)

        response = client.get(reverse("projects:assign", args=[project.pk]))

        assert response.status_code == 403

    def test_unassign_is_soft_and_audited(self, client, manager, employee):
        project = ProjectFactory(owner=manager)
        assignment = assign_to_project(employee, project)
        client.force_login(manager)

        client.post(reverse("projects:unassign", args=[project.pk, assignment.pk]), CONFIRM)

        assignment.refresh_from_db()
        assert assignment.unassigned_at is not None
        assert ProjectAssignment.objects.filter(pk=assignment.pk).exists()
        assert AuditEvent.objects.filter(action=AuditAction.PROJECT_UNASSIGNED).exists()

    def test_unassigning_revokes_visibility_immediately(self, client, manager, employee):
        project = ProjectFactory(owner=manager)
        assignment = assign_to_project(employee, project)
        client.force_login(manager)
        client.post(reverse("projects:unassign", args=[project.pk, assignment.pk]), CONFIRM)

        client.force_login(employee)

        assert client.get(reverse("projects:detail", args=[project.pk])).status_code == 403

    def test_a_double_submitted_unassign_does_not_double_audit(self, client, manager, employee):
        project = ProjectFactory(owner=manager)
        assignment = assign_to_project(employee, project)
        client.force_login(manager)
        url = reverse("projects:unassign", args=[project.pk, assignment.pk])

        client.post(url, CONFIRM)
        client.post(url, CONFIRM)

        assert AuditEvent.objects.filter(action=AuditAction.PROJECT_UNASSIGNED).count() == 1

    def test_unassign_requires_post(self, client, manager, employee):
        project = ProjectFactory(owner=manager)
        assignment = assign_to_project(employee, project)
        client.force_login(manager)

        response = client.get(reverse("projects:unassign", args=[project.pk, assignment.pk]))

        assert response.status_code == 405

    def test_an_employee_cannot_unassign_anyone(self, client, employee):
        project = ProjectFactory()
        assignment = assign_to_project(employee, project)
        client.force_login(employee)

        response = client.post(reverse("projects:unassign", args=[project.pk, assignment.pk]))

        assert response.status_code == 403
        assignment.refresh_from_db()
        assert assignment.is_active

    def test_reassignment_after_removal_works(self, client, manager, employee):
        """The partial unique constraint must not block legitimate re-hiring."""
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        first = assign_to_project(employee, project)
        first.unassign()
        client.force_login(manager)

        client.post(reverse("projects:assign", args=[project.pk]), assignment_payload(employee))

        assert project.is_member(employee)
        assert project.assignments.count() == 2


class TestProjectStatusView:
    def test_status_change_is_audited(self, client, manager):
        project = ProjectFactory(owner=manager, status=ProjectStatus.DRAFT)
        client.force_login(manager)

        client.post(reverse("projects:status", args=[project.pk]), {"status": "ACTIVE"})

        project.refresh_from_db()
        assert project.status == ProjectStatus.ACTIVE
        event = AuditEvent.objects.get(action=AuditAction.PROJECT_STATUS_CHANGED)
        assert event.metadata["new"] == "Active"

    def test_setting_the_same_status_is_rejected(self, client, manager):
        project = ProjectFactory(owner=manager, status=ProjectStatus.ACTIVE)
        client.force_login(manager)

        response = client.post(reverse("projects:status", args=[project.pk]), {"status": "ACTIVE"})

        assert "already Active" in response.content.decode()

    def test_closing_a_project_with_a_team_warns_rather_than_silently_proceeding(
        self, client, manager, employee
    ):
        project = ProjectFactory(owner=manager, status=ProjectStatus.ACTIVE)
        assign_to_project(employee, project)
        client.force_login(manager)

        response = client.post(
            reverse("projects:status", args=[project.pk]), {"status": "COMPLETED"}
        )

        assert "still has people assigned" in response.content.decode()
        project.refresh_from_db()
        assert project.status == ProjectStatus.ACTIVE


class TestMilestones:
    def test_manager_can_add_a_milestone(self, client, manager):
        project = ProjectFactory(owner=manager, due_date=FUTURE)
        client.force_login(manager)

        client.post(
            reverse("projects:milestone_create", args=[project.pk]),
            {"name": "Beta", "order": 1},
        )

        assert project.milestones.filter(name="Beta").exists()

    def test_a_milestone_cannot_outlast_its_project(self, client, manager):
        project = ProjectFactory(owner=manager, due_date=datetime.date(2026, 6, 1))
        client.force_login(manager)

        response = client.post(
            reverse("projects:milestone_create", args=[project.pk]),
            {"name": "Late", "due_date": "2026-12-01", "order": 1},
        )

        assert "after the project" in response.content.decode()
        assert not project.milestones.exists()

    def test_duplicate_milestone_names_are_rejected(self, client, manager):
        project = ProjectFactory(owner=manager)
        client.force_login(manager)
        url = reverse("projects:milestone_create", args=[project.pk])
        client.post(url, {"name": "Beta", "order": 1})

        client.post(url, {"name": "beta", "order": 2})

        assert project.milestones.count() == 1


class TestRollup:
    def test_rollup_counts_only_visible_tasks(self, client, manager, employee):
        """A manager and an employee see counts consistent with the rows they can open."""
        project = ProjectFactory(owner=manager)
        TaskFactory(project=project)
        mine = TaskFactory(project=project)
        assign_to_task(employee, mine)

        client.force_login(manager)
        manager_view = client.get(reverse("projects:detail", args=[project.pk]))

        client.force_login(employee)
        employee_view = client.get(reverse("projects:detail", args=[project.pk]))

        assert manager_view.context["rollup"]["total"] == 2
        assert employee_view.context["rollup"]["total"] == 1

    def test_empty_project_reports_zero_not_a_crash(self, client, manager):
        project = ProjectFactory(owner=manager)
        client.force_login(manager)

        response = client.get(reverse("projects:detail", args=[project.pk]))

        assert response.context["rollup"]["percent"] == 0


class TestOverdue:
    def test_is_overdue_ignores_completed_projects(self, manager):
        finished = ProjectFactory(owner=manager, due_date=PAST, status=ProjectStatus.COMPLETED)
        running = ProjectFactory(owner=manager, due_date=PAST, status=ProjectStatus.ACTIVE)

        assert finished.is_overdue is False
        assert running.is_overdue is True

    def test_current_allocation_ignores_ended_assignments(self, employee):
        ended = assign_to_project(employee, ProjectFactory(), allocation_percent=80)
        assign_to_project(employee, ProjectFactory(), allocation_percent=20)
        ended.unassign()

        assert current_allocation(employee) == 20

    def test_assigned_at_defaults_to_now(self, employee):
        assignment = assign_to_project(employee, ProjectFactory())

        assert (now() - assignment.assigned_at).total_seconds() < 60
