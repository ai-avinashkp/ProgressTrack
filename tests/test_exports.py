"""Phase 9 step 3: CSV export of updates."""

import csv
import datetime
import io

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.timezone import now

from apps.core.models import AuditAction, AuditEvent
from apps.dashboard.exports import HEADER, safe_cell
from apps.reviews.models import ReviewDecision
from apps.reviews.services import decide
from apps.tasks.models import TaskStatus, UpdateStatus
from tests.factories import (
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db
URL = reverse("dashboard:export_updates")


@pytest.fixture
def org():
    manager = ManagerFactory()
    employee = UserFactory(manager=manager, full_name="Zoë Ünal")
    task = TaskFactory(
        project=ProjectFactory(owner=manager, code="EPP-X-1", name="Portal"),
        status=TaskStatus.IN_PROGRESS,
        title="Login flow",
    )
    assign_to_task(employee, task)
    return {"manager": manager, "employee": employee, "task": task}


def submitted(task, author, days_ago=1, **kwargs):
    return TaskUpdateFactory(
        task=task,
        author=author,
        submitted_at=now() - datetime.timedelta(days=days_ago),
        **kwargs,
    )


def download(client, user, **params):
    client.force_login(user)
    response = client.get(URL, params)
    if response.status_code != 200:
        return response, None
    body = b"".join(response.streaming_content).decode("utf-8")
    assert body.startswith("﻿")
    return response, list(csv.reader(io.StringIO(body.removeprefix("﻿"))))


class TestSafeCell:
    @pytest.mark.parametrize("risky", ["=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx"])
    def test_formulas_are_defused(self, risky):
        assert safe_cell(risky) == "'" + risky

    @pytest.mark.parametrize("plain", ["Login flow", "", "a=b", "1+1"])
    def test_plain_text_is_untouched(self, plain):
        assert safe_cell(plain) == plain

    def test_numbers_and_none(self):
        assert safe_cell(40) == 40
        assert safe_cell(None) == ""


class TestExport:
    def test_employees_cannot(self, client, org):
        response, _ = download(client, org["employee"])
        assert response.status_code == 403

    def test_signed_out(self, client):
        assert client.get(URL).status_code == 302

    def test_file_and_headers(self, client, org):
        response, rows = download(client, org["manager"])
        assert response["Content-Type"] == "text/csv; charset=utf-8"
        assert response["Content-Disposition"].startswith(
            'attachment; filename="progresstrack-updates-'
        )
        assert response["Content-Disposition"].endswith('-30d.csv"')
        assert response["Cache-Control"] == "private, no-store"
        assert rows == [HEADER]

    def test_rows(self, client, org):
        update = submitted(
            org["task"],
            org["employee"],
            body_md="Wired **login** and its tests.",
            progress_percent=40,
        )
        decide(update, org["manager"], ReviewDecision.CHANGES_REQUESTED, "Add the *error* case.")

        _, rows = download(client, org["manager"])

        row = dict(zip(HEADER, rows[1], strict=True))
        assert row["Project code"] == "EPP-X-1"
        assert row["Task"] == "Login flow"
        assert row["Author"] == "Zoë Ünal"  # UTF-8 survives
        assert row["Status"] == "Changes requested"
        assert row["Progress %"] == "40"
        assert row["What was done"] == "Wired login and its tests."  # no Markdown syntax
        assert row["Reviewed by"] == org["manager"].full_name
        assert row["Review comment"] == "Add the error case."

    def test_a_formula_in_an_update_cannot_run(self, client, org):
        submitted(org["task"], org["employee"], body_md='=HYPERLINK("https://evil.example","x")')
        _, rows = download(client, org["manager"])
        cell = dict(zip(HEADER, rows[1], strict=True))["What was done"]
        assert cell.startswith("'=")

    def test_never_drafts_and_only_what_you_can_open(self, client, org):
        submitted(org["task"], org["employee"])
        TaskUpdateFactory(task=org["task"], author=org["employee"], status=UpdateStatus.DRAFT)
        elsewhere = TaskFactory(project=ProjectFactory(owner=ManagerFactory()))
        submitted(elsewhere, UserFactory())

        _, rows = download(client, org["manager"])

        assert len(rows) == 2  # header + the one visible, submitted update

    def test_period(self, client, org):
        submitted(org["task"], org["employee"], days_ago=40)
        submitted(org["task"], org["employee"], days_ago=3)
        assert len(download(client, org["manager"], days=7)[1]) == 2
        assert len(download(client, org["manager"], days=90)[1]) == 3

    @pytest.mark.parametrize("days", ["x", "1000", ""])
    def test_unknown_periods_fall_back(self, client, org, days):
        response, _ = download(client, org["manager"], days=days)
        assert response["Content-Disposition"].endswith('-30d.csv"')

    def test_audited(self, client, org):
        submitted(org["task"], org["employee"])
        download(client, org["manager"], days=7)
        event = AuditEvent.objects.get(action=AuditAction.UPDATES_EXPORTED)
        assert event.actor == org["manager"]
        assert event.metadata == {"days": 7, "rows": 1}

    def test_queries_do_not_grow_with_rows(self, client, org):
        def measure():
            client.force_login(org["manager"])
            with CaptureQueriesContext(connection) as ctx:
                b"".join(client.get(URL).streaming_content)
            return len(ctx.captured_queries)

        submitted(org["task"], org["employee"])
        small = measure()
        for _ in range(15):
            submitted(org["task"], org["employee"])
        assert measure() == small

    def test_linked_from_reports(self, client, org):
        client.force_login(org["manager"])
        assert URL in client.get(reverse("dashboard:reports")).text
