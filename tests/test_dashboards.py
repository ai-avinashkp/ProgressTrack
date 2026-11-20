"""Phase 5 role dashboards: right numbers, right audience, bounded queries."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.dashboard import services as dashboard
from apps.tasks.models import TaskStatus, UpdateStatus
from apps.tasks.services import change_status
from tests.factories import (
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

PAST = datetime.date.today() - datetime.timedelta(days=3)


def home(client, user):
    client.force_login(user)
    return client.get(reverse("dashboard:home"))


class TestAttention:
    def test_counts_an_employees_own_open_work(self, client, employee):
        project = ProjectFactory()
        for status in (TaskStatus.IN_PROGRESS, TaskStatus.IN_PROGRESS, TaskStatus.IN_REVIEW):
            assign_to_task(employee, TaskFactory(project=project, status=status))
        late = TaskFactory(project=project, status=TaskStatus.TODO, due_date=PAST)
        assign_to_task(employee, late)
        TaskFactory(project=project, status=TaskStatus.IN_PROGRESS)  # not theirs
        assign_to_task(
            employee, TaskFactory(project=project, status=TaskStatus.DONE, due_date=PAST)
        )

        counts = home(client, employee).context["attention"]

        assert counts["in_progress"] == 2
        assert counts["in_review"] == 1
        assert counts["overdue"] == 1  # a finished task is never overdue

    def test_waiting_and_sent_back_updates(self, client, employee):
        task = TaskFactory(status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)
        change_status(
            task, TaskStatus.BLOCKED, actor=employee, block_reason="ACCESS", block_note="x"
        )
        TaskUpdateFactory(task=task, author=employee, status=UpdateStatus.CHANGES_REQUESTED)

        counts = home(client, employee).context["attention"]

        assert counts["waiting"] == 1
        assert counts["changes_requested"] == 1

    def test_cards_link_to_the_filtered_board(self, client, employee):
        assign_to_task(employee, TaskFactory())

        body = home(client, employee).content.decode()

        assert "/tasks/?status=BLOCKED" in body
        assert "/tasks/?overdue=on" in body

    def test_the_overdue_filter_on_the_board(self, client, employee):
        late = TaskFactory(title="Late one", due_date=PAST)
        fine = TaskFactory(title="Fine one")
        assign_to_task(employee, late)
        assign_to_task(employee, fine)
        client.force_login(employee)

        body = client.get(reverse("tasks:mine"), {"overdue": "on"}).content.decode()

        assert "Late one" in body and "Fine one" not in body


class TestReviewQueue:
    def test_counts_submissions_on_my_projects_but_not_my_own(self, client, manager, employee):
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        TaskUpdateFactory(task=task, author=employee, status=UpdateStatus.SUBMITTED)
        TaskUpdateFactory(task=task, author=manager, status=UpdateStatus.SUBMITTED)
        TaskUpdateFactory(task=task, author=employee, status=UpdateStatus.DRAFT)
        TaskUpdateFactory(status=UpdateStatus.SUBMITTED)  # someone else's project

        assert home(client, manager).context["review_queue"] == 1

    def test_employees_have_no_review_queue(self, client, employee):
        assign_to_task(employee, TaskFactory())

        assert "review_queue" not in home(client, employee).context


class TestWorkload:
    def test_a_managers_direct_reports(self, client, manager):
        busy = UserFactory(manager=manager, full_name="Busy Bee")
        UserFactory(manager=manager, full_name="Idle Ian")
        UserFactory(full_name="Not Mine")
        first, second = ProjectFactory(), ProjectFactory()
        assign_to_project(busy, first, allocation_percent=70)
        assign_to_project(busy, second, allocation_percent=50)
        # Tasks on projects they are already on, so no extra allocation is added.
        for status in (TaskStatus.IN_PROGRESS, TaskStatus.BLOCKED):
            assign_to_task(busy, TaskFactory(project=first, status=status))
        assign_to_task(busy, TaskFactory(project=second, status=TaskStatus.TODO, due_date=PAST))

        rows = {r["person"].full_name: r for r in home(client, manager).context["workload"]}

        assert set(rows) == {"Busy Bee", "Idle Ian"}
        assert rows["Busy Bee"]["allocation"] == 120
        assert rows["Busy Bee"]["over_capacity"] is True
        assert rows["Busy Bee"]["in_progress"] == 1
        assert rows["Busy Bee"]["waiting"] == 1
        assert rows["Busy Bee"]["overdue"] == 1
        assert rows["Idle Ian"]["allocation"] == 0

    def test_a_director_sees_their_whole_line(self, client):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        employee = UserFactory(manager=manager)
        UserFactory()

        people = {r["person"] for r in home(client, director).context["workload"]}

        assert people == {manager, employee}

    def test_query_count_does_not_grow_with_the_team(self, client, manager):
        def measure():
            client.force_login(manager)
            with CaptureQueriesContext(connection) as ctx:
                client.get(reverse("dashboard:home"))
            return len(ctx.captured_queries)

        UserFactory(manager=manager)
        small = measure()
        for _ in range(6):
            person = UserFactory(manager=manager)
            assign_to_task(person, TaskFactory(status=TaskStatus.IN_PROGRESS))
        large = measure()

        assert large == small


class TestUnassigned:
    def test_lists_only_verified_employees_on_no_project(self, client, manager, unverified_user):
        idle = UserFactory(full_name="Idle Person")
        assign_to_project(UserFactory(full_name="Busy Person"), ProjectFactory())

        found = home(client, manager).context["unassigned"]

        names = [p.full_name for p in found["people"]]
        assert "Idle Person" in names
        assert "Busy Person" not in names
        assert unverified_user not in found["people"]
        assert idle in found["people"]

    def test_hidden_from_employees(self, client, employee):
        assert "unassigned" not in home(client, employee).context


class TestDirectorAndAdmin:
    def test_waiting_reasons_for_a_director(self, client):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        worker = UserFactory(manager=manager)
        for reason in ("REQUIREMENT", "REQUIREMENT", "ACCESS"):
            task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
            assign_to_task(worker, task)
            change_status(
                task, TaskStatus.BLOCKED, actor=worker, block_reason=reason, block_note="n"
            )

        reasons = home(client, director).context["waiting_reasons"]

        assert reasons[0] == {"label": "Requirement missing or unclear", "count": 2}

    def test_admin_sees_health_and_recent_activity(self, client, administrator):
        response = home(client, administrator)
        names = {c["name"] for c in response.context["health"]}

        assert names == {"Redis cache", "Task queue", "Database"}
        assert "Recent activity" in response.content.decode()

    def test_health_never_raises(self, monkeypatch):
        def broken(*args, **kwargs):
            raise ConnectionError("down")

        monkeypatch.setattr("django.core.cache.cache.set", broken)

        checks = {c["name"]: c for c in dashboard.system_health()}

        assert checks["Redis cache"]["ok"] is False

    def test_non_admins_get_no_system_section(self, client, manager):
        assert "health" not in home(client, manager).context
