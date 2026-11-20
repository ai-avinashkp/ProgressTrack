"""Phase 5 step 3: HTMX interactions, and that each one still works without JS."""

import pytest
from django.urls import reverse

from apps.tasks.models import TaskStatus
from tests.factories import ProjectFactory, TaskFactory, UserFactory, assign_to_task

pytestmark = pytest.mark.django_db

HX = {"HTTP_HX_REQUEST": "true"}


class TestLiveTaskFilter:
    def test_htmx_gets_only_the_board(self, client, employee):
        assign_to_task(employee, TaskFactory(title="Alpha task"))
        assign_to_task(employee, TaskFactory(title="Beta task"))
        client.force_login(employee)

        response = client.get(reverse("tasks:mine"), {"q": "alp"}, **HX)
        body = response.content.decode()

        assert "<html" not in body and "<header" not in body
        assert "Alpha task" in body and "Beta task" not in body
        assert "1 task" in body

    def test_without_htmx_it_is_a_full_page(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("tasks:mine"), {"q": "x"}).content.decode()

        assert "<html" in body and 'id="board"' in body

    def test_the_form_pushes_the_url_and_targets_the_board(self, client, employee):
        client.force_login(employee)

        body = client.get(reverse("tasks:mine")).content.decode()

        assert 'hx-target="#board"' in body
        assert 'hx-push-url="true"' in body
        assert "<noscript>" in body  # a submit button exists when JS does not


class TestLiveProjectSearch:
    def test_htmx_gets_only_the_list_and_skips_the_dashboard(self, client, manager):
        ProjectFactory(owner=manager, name="Portal")
        ProjectFactory(owner=manager, name="Metrics")
        client.force_login(manager)

        response = client.get(reverse("dashboard:home"), {"q": "port"}, **HX)
        body = response.content.decode()

        assert "Portal" in body and "Metrics" not in body
        assert "<html" not in body
        assert "workload" not in response.context  # sections are not computed for a swap


class TestStatusDialog:
    def test_htmx_gets_the_bare_form_posting_to_the_status_view(self, client, employee):
        task = TaskFactory(status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)
        client.force_login(employee)
        url = reverse("tasks:status", args=[task.pk])

        body = client.get(url, **HX).content.decode()

        assert "<html" not in body
        assert f'action="{url}"' in body

    def test_task_page_has_the_dialog_and_a_no_js_link(self, client, employee):
        task = TaskFactory(status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)
        client.force_login(employee)
        url = reverse("tasks:status", args=[task.pk])

        body = client.get(reverse("tasks:detail", args=[task.pk])).content.decode()

        assert f'href="{url}"' in body and f'hx-get="{url}"' in body
        assert 'id="status-modal"' in body and 'role="dialog"' in body

    def test_a_post_from_the_dialog_still_validates_as_a_full_page(self, client, employee):
        task = TaskFactory(status=TaskStatus.IN_PROGRESS)
        assign_to_task(employee, task)
        client.force_login(employee)

        response = client.post(
            reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.BLOCKED}, **HX
        )

        assert "<html" in response.content.decode()
        assert "Say what kind of thing" in response.content.decode()


class TestLoadMore:
    def test_people_are_paged_with_a_load_more_row(self, client, administrator):
        for n in range(30):
            UserFactory(full_name=f"Person {n:02d}")
        client.force_login(administrator)

        first = client.get(reverse("accounts:user_list"))

        assert len(first.context["people"]) == 25
        assert 'id="load-more"' in first.content.decode()

    def test_load_more_returns_just_the_next_rows(self, client, administrator):
        for n in range(30):
            UserFactory(full_name=f"Person {n:02d}")
        client.force_login(administrator)

        nxt = client.get(reverse("accounts:user_list"), {"page": 2}, **HX)
        body = nxt.content.decode()

        assert "<html" not in body and "<tr>" in body
        assert 'id="load-more"' not in body  # 31 people: page 2 is the last

    def test_filters_survive_load_more(self, client, administrator):
        for n in range(30):
            UserFactory(full_name=f"Match {n:02d}")
        UserFactory(full_name="Other")
        client.force_login(administrator)

        body = client.get(reverse("accounts:user_list"), {"q": "match"}).content.decode()

        assert "q=match" in body.split('id="load-more"')[1]
