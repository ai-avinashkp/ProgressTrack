"""Phase 6 step 2: writing, submitting, and reading task updates.

The two guarantees under test: drafts are private, and a submitted update is
permanent (hard rule 3). Plus each §7 submission rule that exists before
screenshots do (rules 5 and 6 arrive with uploads in step 3).
"""

import datetime
import html

import pytest
from django.urls import reverse

from apps.core import policy
from apps.core.models import AuditAction, AuditEvent
from apps.tasks.models import Subtask, SubtaskStatus, TaskStatus, TaskUpdate, UpdateStatus
from apps.tasks.updates import timeline
from tests.factories import (
    CONFIRM,
    AdminFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

TODAY = datetime.date.today()


def payload(**overrides):
    data = {
        "body_md": "Wired up the **login** form and its tests.",
        "blockers_md": "",
        "work_date": TODAY.isoformat(),
        "hours_spent": "3.5",
        "progress_percent": 40,
        "regression_reason": "",
    }
    data.update(overrides)
    return data


@pytest.fixture
def held(employee):
    """A task the employee holds, on a manager's project."""
    manager = ManagerFactory()
    task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
    assign_to_task(employee, task)
    return task


def new_url(task):
    return reverse("tasks:update_create", args=[task.pk])


class TestDrafts:
    def test_saving_a_draft(self, client, employee, held):
        client.force_login(employee)

        response = client.post(new_url(held), payload(intent="draft"))

        update = TaskUpdate.objects.get(task=held)
        assert response.status_code == 302
        assert update.status == UpdateStatus.DRAFT
        assert update.author == employee
        assert "<strong>login</strong>" in update.body_html

    def test_a_second_write_reopens_the_same_draft(self, client, employee, held):
        client.force_login(employee)
        client.post(new_url(held), payload(intent="draft"))

        response = client.get(new_url(held))

        draft = TaskUpdate.objects.get(task=held)
        assert response.url == reverse("tasks:update_edit", args=[draft.pk])

    def test_editing_a_draft(self, client, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        client.force_login(employee)

        client.post(
            reverse("tasks:update_edit", args=[draft.pk]),
            payload(body_md="Rewritten", intent="draft"),
        )

        draft.refresh_from_db()
        assert draft.body_md == "Rewritten"

    def test_a_draft_is_private_even_from_the_manager_and_admin(self, client, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        manager = held.project.owner
        admin = AdminFactory()

        for viewer in (manager, admin):
            fresh = type(viewer).objects.get(pk=viewer.pk)
            assert policy.can_view_update(fresh, draft) is False
            assert draft not in TaskUpdate.objects.visible_to(fresh)
            client.force_login(viewer)
            assert client.get(reverse("tasks:update_detail", args=[draft.pk])).status_code == 403

        assert policy.can_view_update(employee, draft) is True
        assert draft in TaskUpdate.objects.visible_to(employee)

    def test_the_task_page_shows_my_draft_as_mine_not_in_the_timeline(self, client, employee, held):
        TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT, body_md="Mine")
        client.force_login(employee)

        response = client.get(reverse("tasks:detail", args=[held.pk]))

        assert response.context["my_draft"] is not None
        assert response.context["updates"] == []
        assert "Continue your draft" in response.content.decode()

    def test_discarding_a_draft_is_confirmed_and_soft(self, client, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        client.force_login(employee)
        url = reverse("tasks:update_discard", args=[draft.pk])

        assert 'name="confirmed" value="1"' in client.post(url).content.decode()
        client.post(url, CONFIRM)

        assert not TaskUpdate.objects.filter(pk=draft.pk).exists()
        assert TaskUpdate.all_objects.filter(pk=draft.pk).exists()
        assert AuditEvent.objects.filter(action=AuditAction.UPDATE_DRAFT_DISCARDED).exists()

    def test_someone_else_cannot_touch_my_draft(self, client, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        colleague = UserFactory()
        assign_to_task(colleague, held)
        client.force_login(colleague)

        assert client.get(reverse("tasks:update_edit", args=[draft.pk])).status_code == 403
        assert client.post(reverse("tasks:update_discard", args=[draft.pk])).status_code == 403


class TestSubmitting:
    def test_submit_is_confirmed_then_permanent(self, client, employee, held):
        client.force_login(employee)

        first = client.post(new_url(held), payload(intent="submit"))
        assert "can't be edited or deleted" in html.unescape(first.content.decode())
        assert not TaskUpdate.objects.filter(task=held).exists()

        client.post(new_url(held), {**payload(intent="submit"), **CONFIRM})

        update = TaskUpdate.objects.get(task=held)
        assert update.status == UpdateStatus.SUBMITTED
        assert update.submitted_at is not None
        assert (
            AuditEvent.objects.get(action=AuditAction.UPDATE_SUBMITTED).metadata["progress"] == 40
        )

    def test_a_submitted_update_can_never_be_edited_or_discarded(self, client, employee, held):
        update = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.SUBMITTED)
        client.force_login(employee)

        assert client.get(reverse("tasks:update_edit", args=[update.pk])).status_code == 403
        assert (
            client.post(reverse("tasks:update_discard", args=[update.pk]), CONFIRM).status_code
            == 403
        )
        assert policy.can_delete_update(employee, update) is False

    def test_it_appears_in_the_timeline_for_the_manager(self, client, employee, held):
        TaskUpdateFactory(
            task=held, author=employee, status=UpdateStatus.SUBMITTED, body_md="Did **x**"
        )
        client.force_login(held.project.owner)

        body = client.get(reverse("tasks:detail", args=[held.pk])).content.decode()

        assert "<strong>x</strong>" in body

    def test_rule_1_only_the_assignee_writes(self, client, held):
        stranger = UserFactory()
        client.force_login(stranger)

        assert client.post(new_url(held), payload(intent="submit")).status_code == 403

    def test_rule_2_a_cancelled_task_takes_no_new_update(self, client, employee, held):
        held.status = TaskStatus.CANCELLED
        held.save()
        client.force_login(employee)

        assert client.get(new_url(held)).status_code == 403

    def test_a_draft_started_before_cancellation_cannot_be_submitted(self, client, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        held.status = TaskStatus.CANCELLED
        held.save()
        client.force_login(employee)

        response = client.post(
            reverse("tasks:update_edit", args=[draft.pk]), {**payload(intent="submit"), **CONFIRM}
        )

        assert response.status_code == 403
        draft.refresh_from_db()
        assert draft.status == UpdateStatus.DRAFT

    @pytest.mark.parametrize("body", ["", "   ", "**  **", "***"])
    def test_rule_3_markup_alone_is_not_an_update(self, client, employee, held, body):
        client.force_login(employee)

        response = client.post(new_url(held), {**payload(body_md=body, intent="submit"), **CONFIRM})

        assert response.status_code == 200
        assert not TaskUpdate.objects.filter(task=held, status=UpdateStatus.SUBMITTED).exists()

    def test_rule_4_progress_cannot_silently_go_backwards(self, client, employee, held):
        TaskUpdateFactory(
            task=held, author=employee, status=UpdateStatus.APPROVED, progress_percent=60
        )
        client.force_login(employee)

        refused = client.post(
            new_url(held), {**payload(progress_percent=30, intent="submit"), **CONFIRM}
        )
        assert "below the last approved 60%" in refused.content.decode()

        no_reason = client.post(
            new_url(held),
            {**payload(progress_percent=30, is_regression="on", intent="submit"), **CONFIRM},
        )
        assert "Say why progress went backwards" in no_reason.content.decode()

        client.post(
            new_url(held),
            {
                **payload(
                    progress_percent=30,
                    is_regression="on",
                    regression_reason="Found a data bug; redoing the import.",
                    intent="submit",
                ),
                **CONFIRM,
            },
        )
        update = TaskUpdate.objects.get(task=held, status=UpdateStatus.SUBMITTED)
        assert update.is_regression is True

    def test_a_regression_flag_without_a_drop_is_dropped(self, client, employee, held):
        client.force_login(employee)

        client.post(
            new_url(held),
            {
                **payload(
                    progress_percent=50, is_regression="on", regression_reason="x", intent="submit"
                ),
                **CONFIRM,
            },
        )

        assert TaskUpdate.objects.get(task=held).is_regression is False

    def test_drafts_may_be_lower_than_the_floor(self, client, employee, held):
        """The checks are for submission; a half-written draft saves without arguing."""
        TaskUpdateFactory(
            task=held, author=employee, status=UpdateStatus.APPROVED, progress_percent=60
        )
        client.force_login(employee)

        client.post(new_url(held), payload(progress_percent=10, body_md="wip", intent="draft"))

        assert TaskUpdate.objects.filter(task=held, status=UpdateStatus.DRAFT).exists()

    def test_rule_7_hourly_limit(self, client, employee, held, settings):
        settings.MAX_UPDATES_PER_TASK_PER_HOUR = 2
        client.force_login(employee)
        for _ in range(2):
            client.post(new_url(held), {**payload(intent="submit"), **CONFIRM})

        response = client.post(new_url(held), {**payload(intent="submit"), **CONFIRM})

        assert "in the last hour" in response.content.decode()
        assert TaskUpdate.objects.filter(task=held, status=UpdateStatus.SUBMITTED).count() == 2

    def test_future_dates_and_huge_hours_are_refused(self, client, employee, held):
        client.force_login(employee)
        tomorrow = (TODAY + datetime.timedelta(days=1)).isoformat()

        body = client.post(
            new_url(held), payload(work_date=tomorrow, hours_spent="30", intent="draft")
        ).content.decode()

        assert "can't have happened in the future" in html.unescape(body)
        assert "at most 24 hours" in body


class TestProgressFromSubtasks:
    def test_the_counted_figure_is_used_and_not_asked_for(self, client, employee, held):
        Subtask.objects.create(
            task=held,
            title="a",
            created_by=held.project.owner,
            status=SubtaskStatus.DONE,
            completion_md="did it",
        )
        Subtask.objects.create(task=held, title="b", created_by=held.project.owner)
        held.refresh_from_db()
        client.force_login(employee)

        form = client.get(new_url(held)).context["form"]
        client.post(new_url(held), {**payload(progress_percent=99, intent="submit"), **CONFIRM})

        assert "progress_percent" not in form.fields
        assert TaskUpdate.objects.get(task=held).progress_percent == 50


class TestTimeline:
    def test_newest_first_with_progress_change(self, employee, held):
        old = TaskUpdateFactory(
            task=held, author=employee, progress_percent=20, status=UpdateStatus.APPROVED
        )
        new = TaskUpdateFactory(
            task=held, author=employee, progress_percent=45, status=UpdateStatus.SUBMITTED
        )
        TaskUpdate.objects.filter(pk=old.pk).update(
            submitted_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        )
        TaskUpdate.objects.filter(pk=new.pk).update(
            submitted_at=datetime.datetime(2026, 2, 1, tzinfo=datetime.UTC)
        )

        entries = timeline(employee, held)

        assert [e["update"].pk for e in entries] == [new.pk, old.pk]
        assert entries[0]["delta"] == 25
        assert entries[1]["delta"] is None

    def test_respects_visibility(self, employee, held):
        TaskUpdateFactory(task=held, status=UpdateStatus.SUBMITTED)
        outsider = UserFactory()

        assert timeline(outsider, held) == []

    def test_the_permalink(self, client, employee, held):
        update = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.SUBMITTED)
        client.force_login(held.project.owner)

        response = client.get(reverse("tasks:update_detail", args=[update.pk]))

        assert response.status_code == 200
        assert response.context["can_edit"] is False


class TestPolicies:
    def test_submit_and_delete_policies(self, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        stranger_draft = TaskUpdateFactory(task=held, status=UpdateStatus.DRAFT)

        assert policy.can_submit_update(employee, draft) is True
        assert policy.can_delete_update(employee, draft) is True
        assert policy.can_submit_update(employee, stranger_draft) is False

    def test_drafts_never_reach_the_review_queue(self, employee, held):
        TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        manager = type(held.project.owner).objects.get(pk=held.project.owner_id)

        assert TaskUpdate.objects.visible_to(manager).count() == 0
