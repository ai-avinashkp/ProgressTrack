"""Phase 9 step 2: /reports/ — productivity, workload, and what needs a look."""

import datetime
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.timezone import now

from apps.core import policy
from apps.tasks.models import BlockReason, TaskBlock, TaskStatus, UpdateStatus
from tests.factories import (
    AdminFactory,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db
URL = reverse("dashboard:reports")


@pytest.fixture
def org():
    director = DirectorFactory()
    manager = ManagerFactory(manager=director)
    alice = UserFactory(manager=manager, full_name="Alice")
    bob = UserFactory(manager=manager, full_name="Bob")
    project = ProjectFactory(owner=manager)
    task = TaskFactory(project=project, status=TaskStatus.IN_PROGRESS)
    assign_to_task(alice, task)
    return {
        "director": director,
        "manager": manager,
        "alice": alice,
        "bob": bob,
        "project": project,
        "task": task,
    }


def update(task, author, days_ago=1, status=UpdateStatus.APPROVED, hours="2"):
    return TaskUpdateFactory(
        task=task,
        author=author,
        status=status,
        hours_spent=Decimal(hours),
        submitted_at=now() - datetime.timedelta(days=days_ago),
    )


def page(client, user, **params):
    client.force_login(user)
    return client.get(URL, params)


def row_for(response, person):
    return next(r for r in response.context["productivity"] if r["person"] == person)


class TestAccess:
    def test_who_may_open_it(self, client, org):
        assert page(client, org["manager"]).status_code == 200
        assert page(client, org["director"]).status_code == 200
        assert page(client, AdminFactory()).status_code == 200
        assert page(client, org["alice"]).status_code == 403

    def test_signed_out(self, client):
        assert client.get(URL).status_code == 302

    def test_policy(self, org):
        assert policy.can_view_reports(org["manager"]) is True
        assert policy.can_view_reports(org["alice"]) is False
        org["manager"].is_active = False
        assert policy.can_view_reports(org["manager"]) is False

    def test_linked_from_home_for_those_who_can(self, client, org):
        client.force_login(org["manager"])
        assert URL in client.get(reverse("dashboard:home")).text
        client.force_login(org["alice"])
        assert URL not in client.get(reverse("dashboard:home")).text


class TestProductivity:
    def test_counts_hours_and_reviews(self, client, org):
        task, alice = org["task"], org["alice"]
        update(task, alice, status=UpdateStatus.APPROVED, hours="3")
        update(task, alice, status=UpdateStatus.APPROVED, hours="2.5")
        update(task, alice, status=UpdateStatus.CHANGES_REQUESTED, hours="1")
        update(task, alice, status=UpdateStatus.SUBMITTED, hours="1")
        update(task, alice, status=UpdateStatus.DRAFT, hours="9")  # not counted

        row = row_for(page(client, org["manager"]), alice)

        assert row["updates"] == 4
        assert row["hours"] == Decimal("7.5")
        assert (row["approved"], row["sent_back"], row["waiting"]) == (2, 1, 1)
        assert row["approval_rate"] == 67
        assert row["last_update"] is not None

    def test_nothing_reviewed_is_no_rate_not_zero(self, client, org):
        row = row_for(page(client, org["manager"]), org["bob"])
        assert (row["updates"], row["approval_rate"], row["last_update"]) == (0, None, None)

    def test_period(self, client, org):
        update(org["task"], org["alice"], days_ago=10)
        assert row_for(page(client, org["manager"], days=7), org["alice"])["updates"] == 0
        assert row_for(page(client, org["manager"], days=30), org["alice"])["updates"] == 1

    @pytest.mark.parametrize("days", ["abc", "365", ""])
    def test_unknown_periods_fall_back(self, client, org, days):
        assert page(client, org["manager"], days=days).context["days"] == 30

    def test_only_their_people(self, client, org):
        stranger = UserFactory(full_name="Stranger")
        people = [r["person"] for r in page(client, org["manager"]).context["productivity"]]
        assert people == [org["alice"], org["bob"]]
        assert stranger not in people

    def test_director_sees_the_whole_line(self, client, org):
        people = {r["person"] for r in page(client, org["director"]).context["productivity"]}
        assert people == {org["manager"], org["alice"], org["bob"]}

    def test_only_updates_the_viewer_could_open(self, client, org):
        """Alice also works on another manager's project; her manager can't
        open those updates, so they aren't counted for them."""
        elsewhere = TaskFactory(project=ProjectFactory(owner=ManagerFactory()))
        assign_to_task(org["alice"], elsewhere)
        update(elsewhere, org["alice"])
        update(org["task"], org["alice"])

        assert row_for(page(client, org["manager"]), org["alice"])["updates"] == 1
        assert row_for(page(client, AdminFactory()), org["alice"])["updates"] == 2


class TestNeedsALook:
    def test_overdue(self, client, org):
        late = org["task"]
        late.due_date = now().date() - datetime.timedelta(days=4)
        late.save()
        done = TaskFactory(
            project=org["project"],
            status=TaskStatus.DONE,
            due_date=now().date() - datetime.timedelta(days=9),
        )
        hidden = TaskFactory(
            project=ProjectFactory(owner=ManagerFactory()),
            due_date=now().date() - datetime.timedelta(days=9),
        )

        overdue = page(client, org["manager"]).context["overdue"]

        assert overdue["total"] == 1
        row = overdue["rows"][0]
        assert (row["task"], row["days"], row["holders"]) == (late, 4, [org["alice"]])
        assert done not in [r["task"] for r in overdue["rows"]]
        assert hidden not in [r["task"] for r in overdue["rows"]]

    def test_open_waits_longest_first(self, client, org):
        other = TaskFactory(project=org["project"], status=TaskStatus.BLOCKED)
        old = TaskBlock.objects.create(
            task=other,
            reason=BlockReason.ACCESS,
            note="VPN",
            raised_by=org["alice"],
            raised_at=now() - datetime.timedelta(days=6),
        )
        new = TaskBlock.objects.create(
            task=org["task"], reason=BlockReason.DECISION, note="Pick one", raised_by=org["alice"]
        )
        TaskBlock.objects.create(
            task=TaskFactory(project=org["project"]),
            reason=BlockReason.OTHER,
            note="done",
            raised_by=org["alice"],
            resolved_at=now(),
        )

        waits = page(client, org["manager"]).context["waits"]

        assert [r["block"] for r in waits["rows"]] == [old, new]
        assert waits["rows"][0]["days"] == 6

    def test_gone_quiet(self, client, org, settings):
        settings.STALE_UPDATE_DAYS = 3
        assignment = org["task"].assignments.get()
        assignment.assigned_at = now() - datetime.timedelta(days=8)
        assignment.save()

        quiet = page(client, org["manager"]).context["quiet"]
        assert [(r["assignment"], r["days"]) for r in quiet["rows"]] == [(assignment, 8)]

        update(org["task"], org["alice"], days_ago=1)
        assert page(client, org["manager"]).context["quiet"]["total"] == 0

    def test_renders_every_section(self, client, org):
        text = page(client, org["manager"]).text
        for heading in (
            "Updates and reviews",
            "workload",
            "Overdue",
            "Waiting on something",
            "Gone quiet",
        ):
            assert heading in text


def test_query_count_does_not_grow_with_the_team(client, org):
    def measure():
        client.force_login(org["manager"])
        with CaptureQueriesContext(connection) as ctx:
            client.get(URL)
        return len(ctx.captured_queries)

    def add_person(n):
        person = UserFactory(manager=org["manager"])
        task = TaskFactory(
            project=org["project"],
            status=TaskStatus.IN_PROGRESS,
            due_date=now().date() - datetime.timedelta(days=n + 1),
        )
        assign_to_task(person, task)
        update(task, person)

    # One of everything first, so every list (and its prefetch) is non-empty in
    # both measurements: what's compared is growth, not empty vs. not.
    add_person(0)
    small = measure()
    for n in range(1, 7):
        add_person(n)
    assert measure() == small
