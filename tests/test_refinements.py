"""Fixes from the post-4c review: open redirect, director query cost, the
"on no project" count, and closing a project that still has a team."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.models import User
from apps.projects.models import ProjectStatus
from tests.factories import (
    CONFIRM,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    UserFactory,
    assign_to_project,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


class TestLoginRedirect:
    @pytest.mark.parametrize(
        "target",
        ["https://evil.example/phish", "//evil.example/phish", "javascript:alert(1)"],
    )
    def test_next_cannot_leave_the_site(self, client, employee, password, target):
        response = client.post(
            f"{reverse('accounts:login')}?next={target}",
            {"email": employee.email, "password": password},
        )

        assert response.status_code == 302
        assert response.url == reverse("dashboard:home")

    def test_a_local_next_is_still_honoured(self, client, employee, password):
        response = client.post(
            f"{reverse('accounts:login')}?next=/tasks/",
            {"email": employee.email, "password": password},
        )

        assert response.url == "/tasks/"


class TestReportingChainMemo:
    def test_a_director_page_walks_the_chain_once(self, client):
        director = DirectorFactory()
        manager = ManagerFactory(manager=director)
        project = ProjectFactory(owner=manager)
        task = TaskFactory(project=project)
        assign_to_task(UserFactory(manager=manager), task)
        client.force_login(director)
        client.get(reverse("tasks:detail", args=[task.pk]))  # warm caches

        with CaptureQueriesContext(connection) as ctx:
            client.get(reverse("tasks:detail", args=[task.pk]))

        chain_walks = [
            q for q in ctx.captured_queries if 'WHERE "accounts_user"."manager_id" IN' in q["sql"]
        ]
        # One walk is depth + 1 queries (here: 3). Before the memo it was 24.
        assert len(chain_walks) <= 3

    def test_the_memo_never_outlives_an_org_chart_change(self):
        director = DirectorFactory()
        same_instance = User.objects.get(pk=director.pk)
        assert same_instance.reporting_chain_ids() == set()

        newcomer = ManagerFactory(manager=director)

        assert same_instance.reporting_chain_ids() == {newcomer.pk}

    def test_the_memo_returns_a_copy(self):
        director = DirectorFactory()
        ManagerFactory(manager=director)
        user = User.objects.get(pk=director.pk)

        user.reporting_chain_ids().clear()

        assert len(user.reporting_chain_ids()) == 1


class TestUnassignedCount:
    def test_counts_only_employees_on_no_project(self, client, manager):
        idle = UserFactory()
        busy = UserFactory()
        assign_to_project(busy, ProjectFactory())
        ended = UserFactory()
        assign_to_project(ended, ProjectFactory()).unassign()
        client.force_login(manager)

        count = client.get(reverse("dashboard:home")).context["unassigned_employee_count"]

        # idle and ended are on nothing; busy is on a project.
        assert count == 2
        assert idle and busy and ended


class TestClosingWithATeam:
    def test_is_allowed_after_a_confirmation_that_names_the_team(self, client, manager, employee):
        project = ProjectFactory(owner=manager, status=ProjectStatus.ACTIVE)
        assign_to_project(employee, project)
        client.force_login(manager)
        url = reverse("projects:status", args=[project.pk])

        preview = client.post(url, {"status": "COMPLETED"})
        assert "1 on the team" in preview.content.decode()

        client.post(url, {"status": "COMPLETED", **CONFIRM})

        project.refresh_from_db()
        assert project.status == ProjectStatus.COMPLETED
        # The team keeps access, as the confirmation said.
        assert project.is_member(employee)
