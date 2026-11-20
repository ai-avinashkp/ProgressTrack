"""'Waiting on something' — a task can't just be Blocked, it says why.

Moving a task to BLOCKED requires a reason from a fixed list plus a note, opens
a TaskBlock, and leaving the status closes it so the wait is measured.
"""

import datetime

import pytest
from django.urls import reverse

from apps.core.models import AuditAction, AuditEvent
from apps.tasks.forms import TaskStatusForm
from apps.tasks.models import BlockReason, TaskBlock, TaskStatus
from apps.tasks.services import change_status, waiting_by_reason
from tests.factories import CONFIRM, ProjectFactory, TaskFactory, assign_to_task

pytestmark = pytest.mark.django_db


@pytest.fixture
def working(employee):
    task = TaskFactory(status=TaskStatus.IN_PROGRESS)
    assign_to_task(employee, task)
    return task


class TestLabels:
    def test_the_relabelled_statuses(self):
        assert TaskStatus.BLOCKED.label == "Waiting on something"
        assert TaskStatus.IN_REVIEW.label == "Ready for review"
        # Stored values are untouched — existing rows mean the same thing.
        assert TaskStatus.BLOCKED.value == "BLOCKED"

    def test_status_page_explains_each_offered_choice(self, client, employee, working):
        client.force_login(employee)

        body = client.get(reverse("tasks:status", args=[working.pk])).content.decode()

        assert "What each choice means" in body
        assert "Finished from your side" in body
        # Not offered to an employee, so not explained either.
        assert "Accepted as complete" not in body


class TestRequiringAReason:
    def test_reason_and_note_are_required(self, employee, working):
        form = TaskStatusForm({"status": TaskStatus.BLOCKED}, task=working, user=employee)

        assert not form.is_valid()
        assert "reason" in form.errors
        assert "note" in form.errors

    def test_a_blank_note_is_not_enough(self, employee, working):
        form = TaskStatusForm(
            {"status": TaskStatus.BLOCKED, "reason": BlockReason.ACCESS, "note": "   "},
            task=working,
            user=employee,
        )

        assert not form.is_valid()
        assert "note" in form.errors

    def test_other_statuses_need_neither(self, employee, working):
        form = TaskStatusForm({"status": TaskStatus.IN_REVIEW}, task=working, user=employee)

        assert form.is_valid(), form.errors

    def test_fields_are_absent_when_waiting_is_not_an_option(self, manager):
        """From Ready for review a task can't go to Waiting, so nothing asks why."""
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_REVIEW)

        form = TaskStatusForm(task=task, user=manager)

        assert "reason" not in form.fields


class TestTheWaitIsRecorded:
    def test_moving_to_waiting_opens_a_block(self, client, employee, working):
        client.force_login(employee)

        client.post(
            reverse("tasks:status", args=[working.pk]),
            {
                "status": TaskStatus.BLOCKED,
                "reason": BlockReason.REQUIREMENT,
                "note": "Spec doesn't say what happens on refund.",
            },
        )

        block = TaskBlock.objects.get(task=working)
        assert block.is_open
        assert block.raised_by == employee
        assert block.get_reason_display() == "Requirement missing or unclear"
        event = AuditEvent.objects.get(action=AuditAction.TASK_STATUS_CHANGED)
        assert event.metadata["note"] == "Spec doesn't say what happens on refund."

    def test_the_task_page_shows_what_it_is_waiting_on(self, client, employee, working):
        change_status(
            working, TaskStatus.BLOCKED, actor=employee, block_reason="ACCESS", block_note="No DB"
        )
        client.force_login(employee)

        body = client.get(reverse("tasks:detail", args=[working.pk])).content.decode()

        assert "Waiting on something: Access or credentials needed" in body
        assert "No DB" in body

    def test_leaving_the_status_closes_it_and_measures_the_wait(self, employee, working):
        change_status(
            working, TaskStatus.BLOCKED, actor=employee, block_reason="DECISION", block_note="x"
        )
        block = TaskBlock.objects.get(task=working)
        TaskBlock.objects.filter(pk=block.pk).update(
            raised_at=block.raised_at - datetime.timedelta(hours=5)
        )

        change_status(working, TaskStatus.IN_PROGRESS, actor=employee)

        block.refresh_from_db()
        assert block.is_open is False
        assert block.resolved_by == employee
        assert block.duration >= datetime.timedelta(hours=5)
        latest = AuditEvent.objects.filter(action=AuditAction.TASK_STATUS_CHANGED).first()
        assert latest.metadata["waited_hours"] >= 5
        assert latest.metadata["waited_on"] == "Decision needed"

    def test_a_manager_cancelling_a_waiting_task_closes_the_wait(self, client, manager, employee):
        task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)
        change_status(
            task,
            TaskStatus.BLOCKED,
            actor=employee,
            block_reason="EXTERNAL",
            block_note="Client data",
        )
        client.force_login(manager)

        client.post(
            reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.CANCELLED, **CONFIRM}
        )

        assert not TaskBlock.objects.filter(task=task, resolved_at__isnull=True).exists()

    def test_each_wait_is_kept_as_history(self, client, employee, working):
        for reason in ("ACCESS", "DEPENDENCY"):
            change_status(
                working, TaskStatus.BLOCKED, actor=employee, block_reason=reason, block_note=reason
            )
            change_status(working, TaskStatus.IN_PROGRESS, actor=employee)
        client.force_login(employee)

        response = client.get(reverse("tasks:detail", args=[working.pk]))

        assert working.blocks.count() == 2
        assert len(response.context["past_blocks"]) == 2
        assert "Past waits (2)" in response.content.decode()

    def test_a_legacy_blocked_task_without_a_reason_still_renders(self, client, employee):
        task = TaskFactory(status=TaskStatus.BLOCKED)
        assign_to_task(employee, task)
        client.force_login(employee)

        body = client.get(reverse("tasks:detail", args=[task.pk])).content.decode()

        assert "No reason was recorded" in body

    def test_waits_can_be_counted_by_reason(self, employee):
        tasks = []
        for reason in ("REQUIREMENT", "REQUIREMENT", "ACCESS"):
            task = TaskFactory(status=TaskStatus.IN_PROGRESS)
            change_status(
                task, TaskStatus.BLOCKED, actor=employee, block_reason=reason, block_note="n"
            )
            tasks.append(task)

        counts = {row["reason"]: row["count"] for row in waiting_by_reason(tasks)}

        assert counts == {"REQUIREMENT": 2, "ACCESS": 1}
