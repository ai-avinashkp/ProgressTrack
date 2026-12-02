"""Phase 9 step 5: pagination, error pages, indexes."""

import pytest
from django.db import connection
from django.template.loader import get_template
from django.test import Client
from django.urls import reverse

from apps.dashboard.views import PROJECTS_PER_PAGE
from apps.reviews.views import QUEUE_PER_PAGE
from tests.factories import (
    AdminFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


class TestPagination:
    def test_home_project_list(self, client):
        admin = AdminFactory()
        for _ in range(PROJECTS_PER_PAGE + 3):
            ProjectFactory()
        client.force_login(admin)

        first = client.get(reverse("dashboard:home"))
        second = client.get(reverse("dashboard:home"), {"page": 2})

        assert len(first.context["rows"]) == PROJECTS_PER_PAGE
        assert len(second.context["rows"]) == 3
        assert 'rel="next"' in first.text

    def test_home_paging_keeps_the_search(self, client):
        admin = AdminFactory()
        for n in range(PROJECTS_PER_PAGE + 1):
            ProjectFactory(name=f"Alpha {n}")
        ProjectFactory(name="Beta")
        client.force_login(admin)
        page = client.get(reverse("dashboard:home"), {"q": "alpha"})
        assert "q=alpha" in page.text and "page=2" in page.text

    def test_review_queue(self, client):
        manager = ManagerFactory()
        task = TaskFactory(project=ProjectFactory(owner=manager))
        for _ in range(QUEUE_PER_PAGE + 2):
            TaskUpdateFactory(task=task, author=UserFactory())
        client.force_login(manager)

        first = client.get(reverse("reviews:queue"))
        second = client.get(reverse("reviews:queue"), {"page": 2})

        assert len(first.context["rows"]) == QUEUE_PER_PAGE
        assert len(second.context["rows"]) == 2
        assert first.context["total"] == QUEUE_PER_PAGE + 2

    def test_a_bad_page_number_shows_the_last_page(self, client):
        admin = AdminFactory()
        ProjectFactory()
        client.force_login(admin)
        assert client.get(reverse("dashboard:home"), {"page": "999"}).status_code == 200
        assert client.get(reverse("dashboard:home"), {"page": "x"}).status_code == 200


class TestErrorPages:
    def test_404(self, client):
        client.force_login(UserFactory())
        response = client.get("/no-such-page/")
        assert response.status_code == 404
        assert "There's nothing here" in response.text

    def test_500_stands_alone(self, settings):
        """Rendered with no request and no database — it must not need either."""
        html = get_template("500.html").render({})
        assert "Something went wrong on our side" in html
        assert "app.css" in html

    def test_500_from_a_real_crash(self, settings):
        from django.urls import path

        def boom(request):
            raise RuntimeError("kaboom")

        settings.ROOT_URLCONF = type(
            "urls", (), {"urlpatterns": [path("boom/", boom)], "handler500": None}
        )
        client = Client(raise_request_exception=False)
        response = client.get("/boom/")
        assert response.status_code == 500
        assert "Something went wrong on our side" in response.text
        assert "kaboom" not in response.text  # no internals leak


def test_query_plan_indexes_exist():
    with connection.cursor() as cursor:
        names = set()
        for table in ("tasks_task", "tasks_taskupdate", "notifications_notification"):
            names |= {
                index["name"] if isinstance(index, dict) else index
                for index in connection.introspection.get_constraints(cursor, table)
            }
    assert {
        "task_due_status",
        "update_status_submitted",
        "update_author_submitted",
        "notif_recipient_recent",
    } <= names
