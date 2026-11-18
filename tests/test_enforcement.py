"""Audit trail and the view/template enforcement helpers."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.template import Context, Template, TemplateSyntaxError
from django.test import RequestFactory

from apps.core import policy
from apps.core.mixins import policy_required
from apps.core.models import AuditAction, AuditEvent, record_audit
from apps.projects.models import Project
from tests.factories import ManagerFactory, ProjectFactory, TaskFactory, assign_to_project

pytestmark = pytest.mark.django_db


@pytest.fixture
def rf():
    return RequestFactory()


class TestRecordAudit:
    def test_records_actor_action_and_target(self, employee):
        project = ProjectFactory()

        event = record_audit(AuditAction.PROJECT_ASSIGNED, actor=employee, target=project)

        assert event.action == AuditAction.PROJECT_ASSIGNED
        assert event.actor == employee
        assert event.target_type == "Project"
        assert event.target_id == str(project.pk)

    def test_keeps_a_readable_label_after_the_actor_is_deleted(self, employee):
        """The FK nulls out; the trail must still say who did it."""
        label = str(employee)
        record_audit(AuditAction.TASK_ASSIGNED, actor=employee)

        employee.delete()
        event = AuditEvent.objects.get()

        assert event.actor is None
        assert event.actor_label == label

    def test_survives_deletion_of_its_target(self):
        """No GenericForeignKey, so no dangling reference."""
        project = ProjectFactory()
        record_audit(AuditAction.PROJECT_ASSIGNED, target=project)

        project.hard_delete()
        event = AuditEvent.objects.get()

        assert event.target_type == "Project"
        assert event.target_label

    def test_stores_arbitrary_metadata(self, manager):
        event = record_audit(AuditAction.LIMIT_OVERRIDDEN, actor=manager, reason="crunch", limit=5)

        assert event.metadata == {"reason": "crunch", "limit": 5}

    def test_captures_request_context(self, rf, employee):
        request = rf.get("/x/", HTTP_USER_AGENT="pytest-agent")

        event = record_audit(AuditAction.TASK_ASSIGNED, actor=employee, request=request)

        assert event.ip_address == "127.0.0.1"
        assert event.user_agent == "pytest-agent"

    def test_accepts_an_anonymous_actor(self):
        event = record_audit(AuditAction.PERMISSION_DENIED, actor=AnonymousUser())

        assert event.actor is None

    def test_a_failure_to_audit_never_breaks_the_caller(self, monkeypatch, employee):
        """Auditing is observability, not business logic.

        A logging failure must not roll back the assignment it was recording.
        """

        def explode(**kwargs):
            raise RuntimeError("database on fire")

        monkeypatch.setattr(AuditEvent.objects, "create", explode)

        assert record_audit(AuditAction.TASK_ASSIGNED, actor=employee) is None


class TestPolicyRequiredDecorator:
    def test_allows_a_permitted_request(self, rf, employee):
        project = ProjectFactory()
        assign_to_project(employee, project)

        @policy_required(policy.can_view_project, model=Project)
        def view(request, obj):
            return obj

        request = rf.get("/p/")
        request.user = type(employee).objects.get(pk=employee.pk)

        assert view(request, pk=project.pk) == project

    def test_denies_an_unassigned_employee_with_403(self, rf, employee):
        """A stale link to someone else's project must not open it."""
        project = ProjectFactory()

        @policy_required(policy.can_view_project, model=Project)
        def view(request, obj):
            return obj

        request = rf.get("/p/")
        request.user = employee

        with pytest.raises(PermissionDenied):
            view(request, pk=project.pk)

    def test_a_denial_is_recorded(self, rf, employee):
        project = ProjectFactory()

        @policy_required(policy.can_view_project, model=Project)
        def view(request, obj):
            return obj

        request = rf.get("/p/")
        request.user = employee

        with pytest.raises(PermissionDenied):
            view(request, pk=project.pk)

        event = AuditEvent.objects.get()
        assert event.action == AuditAction.PERMISSION_DENIED
        assert event.metadata["policy"] == "can_view_project"

    def test_missing_object_is_a_404_not_a_403(self, rf, employee):
        """Distinguishes "gone" from "not yours" for a legitimately stale link."""
        import uuid

        from django.http import Http404

        @policy_required(policy.can_view_project, model=Project)
        def view(request, obj):
            return obj

        request = rf.get("/p/")
        request.user = employee

        with pytest.raises(Http404):
            view(request, pk=uuid.uuid4())

    def test_works_without_a_model_for_actor_only_policies(self, rf, manager, employee):
        @policy_required(policy.can_create_project)
        def view(request):
            return "created"

        request = rf.get("/p/new/")
        request.user = type(manager).objects.get(pk=manager.pk)
        assert view(request) == "created"

        request.user = type(employee).objects.get(pk=employee.pk)
        with pytest.raises(PermissionDenied):
            view(request)

    def test_the_decorator_preserves_the_view_name(self):
        @policy_required(policy.can_create_project)
        def my_view(request):
            return None

        assert my_view.__name__ == "my_view"


class TestPolicyTemplateTag:
    def render(self, template_string, context):
        return Template("{% load policy_tags %}" + template_string).render(Context(context))

    def test_shows_a_control_when_permitted(self, manager):
        project = ProjectFactory(owner=manager)
        fresh = type(manager).objects.get(pk=manager.pk)

        output = self.render(
            '{% can "assign_project" user project as ok %}{{ ok }}',
            {"user": fresh, "project": project},
        )

        assert output.strip() == "True"

    def test_hides_a_control_when_denied(self, employee):
        project = ProjectFactory()

        output = self.render(
            '{% can "assign_project" user project as ok %}{{ ok }}',
            {"user": employee, "project": project},
        )

        assert output.strip() == "False"

    def test_resolves_actor_only_policies(self, manager):
        fresh = type(manager).objects.get(pk=manager.pk)

        output = self.render('{% can "create_project" user as ok %}{{ ok }}', {"user": fresh})

        assert output.strip() == "True"

    def test_an_unknown_policy_raises_rather_than_hiding_forever(self, employee):
        """A typo would otherwise silently hide a control, invisibly to review."""
        with pytest.raises(TemplateSyntaxError, match="Unknown policy"):
            self.render('{% can "frobnicate_widget" user as ok %}', {"user": employee})

    def test_has_role_filter(self, employee, manager):
        assert self.render('{{ user|has_role:"EMPLOYEE" }}', {"user": employee}).strip() == "True"
        assert self.render('{{ user|has_role:"EMPLOYEE" }}', {"user": manager}).strip() == "False"


class TestModelInvariants:
    def test_an_employee_cannot_hold_two_live_project_assignments(self, employee):
        """DB-level backstop against two managers racing on the same form."""
        from django.db.utils import IntegrityError

        project = ProjectFactory()
        assign_to_project(employee, project)

        with pytest.raises(IntegrityError):
            assign_to_project(employee, project)

    def test_reassignment_is_allowed_after_removal(self, employee):
        """The partial constraint must not block legitimate re-hiring."""
        project = ProjectFactory()
        first = assign_to_project(employee, project)
        first.unassign()

        second = assign_to_project(employee, project)

        assert second.is_active
        assert project.assignments.count() == 2

    def test_project_is_member_ignores_removed_assignments(self, employee):
        project = ProjectFactory()
        assignment = assign_to_project(employee, project)
        assert project.is_member(employee) is True

        assignment.unassign()

        assert project.is_member(employee) is False

    def test_task_due_date_cannot_exceed_the_projects(self):
        import datetime

        from django.core.exceptions import ValidationError

        project = ProjectFactory(due_date=datetime.date(2026, 6, 1))
        task = TaskFactory.build(
            project=project,
            due_date=datetime.date(2026, 7, 1),
            created_by=project.owner,
        )

        with pytest.raises(ValidationError, match="due after its project"):
            task.full_clean()

    def test_review_rejects_a_blank_change_request(self):
        from django.core.exceptions import ValidationError

        from apps.reviews.models import ReviewDecision, UpdateReview
        from tests.factories import TaskUpdateFactory

        manager = ManagerFactory()
        review = UpdateReview(
            update=TaskUpdateFactory(),
            reviewer=manager,
            decision=ReviewDecision.CHANGES_REQUESTED,
            comment_md="   ",
        )

        with pytest.raises(ValidationError, match="Say what needs to change"):
            review.full_clean()

    def test_review_rejects_self_review_at_the_model_level(self):
        """Defense in depth: the policy blocks it, and so does the model."""
        from django.core.exceptions import ValidationError

        from apps.reviews.models import ReviewDecision, UpdateReview
        from tests.factories import TaskUpdateFactory

        manager = ManagerFactory()
        update = TaskUpdateFactory(author=manager)
        review = UpdateReview(update=update, reviewer=manager, decision=ReviewDecision.APPROVED)

        with pytest.raises(ValidationError, match="cannot review your own"):
            review.full_clean()
