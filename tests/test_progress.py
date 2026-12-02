"""Phase 9 step 1: project progress weighted by task estimates."""

import random
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.projects.progress import weighted_percent, weighted_percent_by_project
from apps.tasks.models import Task, TaskStatus
from tests.factories import ManagerFactory, ProjectFactory, TaskFactory, UserFactory, assign_to_task

pytestmark = pytest.mark.django_db


@pytest.fixture
def project():
    return ProjectFactory(owner=ManagerFactory())


def task(project, progress, estimate=None, status=TaskStatus.IN_PROGRESS):
    t = TaskFactory(
        project=project,
        status=status,
        estimated_hours=None if estimate is None else Decimal(estimate),
    )
    # progress_percent is counted, never set (rule 3b) — except as fixture data.
    Task.objects.filter(pk=t.pk).update(progress_percent=progress)
    t.refresh_from_db()
    return t


def both(project):
    """The figure from each implementation; they must agree."""
    tasks = list(Task.objects.filter(project=project))
    python = weighted_percent(tasks)
    sql = weighted_percent_by_project(Task.objects.filter(project=project)).get(
        project.pk, {"percent": 0, "estimated": 0, "counted": 0}
    )
    assert python == sql
    return python


class TestRule:
    def test_no_estimates_is_the_plain_mean(self, project):
        task(project, 100)
        task(project, 0)
        task(project, 50)
        assert both(project) == {"percent": 50, "estimated": 0, "counted": 3}

    def test_bigger_tasks_count_for_more(self, project):
        task(project, 100, estimate=30)
        task(project, 0, estimate=10)
        assert both(project)["percent"] == 75  # the plain mean would say 50

    def test_an_unestimated_task_weighs_as_the_average_estimate(self, project):
        task(project, 100, estimate=30)
        task(project, 0, estimate=10)
        task(project, 0)  # weighted as 20 h
        assert both(project) == {"percent": 50, "estimated": 2, "counted": 3}

    def test_done_is_100_and_cancelled_is_left_out(self, project):
        task(project, 60, estimate=10, status=TaskStatus.DONE)
        task(project, 0, estimate=10)
        task(project, 0, estimate=1000, status=TaskStatus.CANCELLED)
        assert both(project) == {"percent": 50, "estimated": 2, "counted": 2}

    def test_zero_estimates_count_as_none(self, project):
        task(project, 100, estimate=0)
        task(project, 0, estimate=0)
        assert both(project) == {"percent": 50, "estimated": 0, "counted": 2}

    def test_empty(self, project):
        assert both(project) == {"percent": 0, "estimated": 0, "counted": 0}

    def test_sql_and_python_agree_on_random_projects(self):
        rng = random.Random(2026)  # noqa: S311 (seeded test data)
        for _ in range(25):
            p = ProjectFactory()
            for _ in range(rng.randint(1, 8)):
                task(
                    p,
                    rng.randint(0, 100),
                    estimate=rng.choice([None, None, 0, 1, 2.5, 8, 40]),
                    status=rng.choice(
                        [
                            TaskStatus.TODO,
                            TaskStatus.IN_PROGRESS,
                            TaskStatus.DONE,
                            TaskStatus.CANCELLED,
                        ]
                    ),
                )
            both(p)

    def test_one_query_for_any_number_of_projects(self):
        for _ in range(5):
            p = ProjectFactory()
            task(p, 10, estimate=3)
            task(p, 90)
        with CaptureQueriesContext(connection) as ctx:
            result = weighted_percent_by_project(Task.objects.all())
        assert len(result) == 5
        assert len(ctx.captured_queries) == 1


class TestOnThePage:
    def test_dashboard_uses_the_weighted_figure(self, client, project):
        task(project, 100, estimate=30)
        task(project, 0, estimate=10)
        client.force_login(project.owner)

        rows = client.get(reverse("dashboard:home")).context["rows"]

        assert next(r for r in rows if r["project"] == project)["progress"] == 75

    def test_an_employee_sees_progress_over_their_own_tasks(self, client, project):
        employee = UserFactory()
        mine = task(project, 20, estimate=5)
        task(project, 100, estimate=50)  # not theirs: not in their figure
        assign_to_task(employee, mine)
        client.force_login(employee)

        detail = client.get(reverse("projects:detail", args=[project.pk]))

        assert detail.context["rollup"]["percent"] == 20

    def test_project_page_says_how_it_was_weighted(self, client, project):
        task(project, 100, estimate=30)
        task(project, 0)
        client.force_login(project.owner)
        page = client.get(reverse("projects:detail", args=[project.pk])).text
        assert "Weighted by estimate: 1 of 2 tasks estimated." in page

    def test_project_page_without_estimates(self, client, project):
        task(project, 40)
        client.force_login(project.owner)
        page = client.get(reverse("projects:detail", args=[project.pk])).text
        assert "No estimates yet, so every task counts equally." in page
