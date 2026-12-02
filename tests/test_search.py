"""Phase 9 step 4: global search, scoped by visible_to."""

import pytest
from django.urls import reverse

from apps.tasks.models import TaskStatus, UpdateStatus
from tests.factories import (
    AdminFactory,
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
URL = reverse("dashboard:search")


@pytest.fixture
def org():
    director = DirectorFactory()
    manager = ManagerFactory(manager=director)
    alice = UserFactory(manager=manager, full_name="Alice Ahmed")
    bob = UserFactory(manager=manager, full_name="Bob Brown")
    project = ProjectFactory(owner=manager, code="EPP-ZEBRA", name="Zebra portal")
    assign_to_project(alice, project)
    assign_to_project(bob, project)
    mine = TaskFactory(project=project, title="Zebra login", status=TaskStatus.IN_PROGRESS)
    theirs = TaskFactory(project=project, title="Zebra billing", status=TaskStatus.IN_PROGRESS)
    assign_to_task(alice, mine)
    assign_to_task(bob, theirs)
    other = ProjectFactory(owner=ManagerFactory(), code="EPP-OTHER", name="Zebra secret")
    TaskFactory(project=other, title="Zebra hidden")
    return {
        "director": director,
        "manager": manager,
        "alice": alice,
        "bob": bob,
        "project": project,
        "mine": mine,
        "theirs": theirs,
    }


def results(client, user, q):
    client.force_login(user)
    return client.get(URL, {"q": q}).context["results"]


def titles(group):
    return sorted(
        getattr(r, "title", None) or getattr(r, "name", None) or str(r.pk) for r in group["rows"]
    )


class TestScope:
    def test_an_employee_finds_only_their_own_work(self, client, org):
        found = results(client, org["alice"], "zebra")
        assert titles(found["projects"]) == ["Zebra portal"]
        # Being on the project doesn't reveal Bob's task (zero default access).
        assert titles(found["tasks"]) == ["Zebra login"]

    def test_a_manager_finds_their_project_but_not_anothers(self, client, org):
        found = results(client, org["manager"], "zebra")
        assert titles(found["projects"]) == ["Zebra portal"]
        assert titles(found["tasks"]) == ["Zebra billing", "Zebra login"]

    def test_updates_follow_update_visibility(self, client, org):
        TaskUpdateFactory(task=org["mine"], author=org["alice"], body_md="Fixed the zebra bug")
        TaskUpdateFactory(task=org["theirs"], author=org["bob"], body_md="Zebra invoices done")

        assert results(client, org["alice"], "zebra")["updates"]["total"] == 1
        assert results(client, org["manager"], "zebra")["updates"]["total"] == 2

    def test_drafts_are_never_found(self, client, org):
        TaskUpdateFactory(
            task=org["mine"], author=org["alice"], status=UpdateStatus.DRAFT, body_md="zebra wip"
        )
        assert results(client, org["alice"], "wip")["updates"]["total"] == 0
        assert results(client, org["manager"], "wip")["updates"]["total"] == 0

    @pytest.mark.parametrize("who", ["alice", "bob", "manager", "director", "admin"])
    def test_every_result_opens_for_the_person_who_found_it(self, client, org, who):
        """Search and the detail pages must agree, or a result would 403."""
        TaskUpdateFactory(task=org["mine"], author=org["alice"], body_md="zebra stripes")
        TaskUpdateFactory(task=org["theirs"], author=org["bob"], body_md="zebra hooves")
        user = AdminFactory() if who == "admin" else org[who]
        found = results(client, user, "zebra")

        urls = (
            [reverse("projects:detail", args=[p.pk]) for p in found["projects"]["rows"]]
            + [reverse("tasks:detail", args=[t.pk]) for t in found["tasks"]["rows"]]
            + [reverse("tasks:update_detail", args=[u.pk]) for u in found["updates"]["rows"]]
        )
        assert urls
        for url in urls:
            assert client.get(url).status_code == 200, url


class TestMatching:
    def test_every_word_must_match(self, client, org):
        assert titles(results(client, org["manager"], "zebra login")["tasks"]) == ["Zebra login"]
        assert results(client, org["manager"], "zebra nothing")["tasks"]["total"] == 0

    def test_case_and_fields(self, client, org):
        assert results(client, org["manager"], "epp-zebra")["projects"]["total"] == 1
        TaskUpdateFactory(task=org["mine"], author=org["alice"], body_md="done")
        assert results(client, org["manager"], "ahmed")["updates"]["total"] == 1

    def test_like_wildcards_are_literal(self, client, org):
        assert results(client, org["manager"], "%_%")["tasks"]["total"] == 0

    def test_too_short_and_empty(self, client, org):
        client.force_login(org["manager"])
        short = client.get(URL, {"q": "z"})
        assert short.context["too_short"] is True
        assert "Type a little more." in short.text
        empty = client.get(URL)
        assert empty.context["results"] is None
        assert empty.context["too_short"] is False

    def test_long_queries_are_cut(self, client, org):
        client.force_login(org["manager"])
        assert len(client.get(URL, {"q": "zebra " * 100}).context["query"]) == 200


class TestPage:
    def test_snippets_come_from_the_sanitized_html(self, client, org):
        TaskUpdateFactory(
            task=org["mine"],
            author=org["alice"],
            body_md="**zebra** <script>alert(1)</script>",
        )
        client.force_login(org["alice"])
        page = client.get(URL, {"q": "zebra"}).text
        assert "**zebra**" not in page  # not the Markdown source
        assert "<script>alert(1)</script>" not in page

    def test_snippets_are_escaped_exactly_once(self, client, org):
        TaskUpdateFactory(
            task=org["mine"], author=org["alice"], body_md="zebra: Q&A <b>not bold</b>"
        )
        client.force_login(org["alice"])
        page = client.get(URL, {"q": "zebra"}).text
        # Shown as "Q&A <b>not bold</b>": escaped once, never twice, never live.
        assert "Q&amp;A &lt;b&gt;not bold&lt;/b&gt;" in page
        assert "&amp;amp;" not in page
        assert "<b>not bold</b>" not in page

    def test_as_text_filter(self):
        from apps.core.templatetags.text_tags import as_text

        assert as_text("<p>A &amp; B &lt;i&gt;</p>") == "A & B <i>"
        assert as_text(None) == ""

    def test_search_box_in_the_header_when_signed_in(self, client, org):
        client.force_login(org["alice"])
        assert 'id="site-search"' in client.get(reverse("dashboard:home")).text
        client.logout()
        assert 'id="site-search"' not in client.get(reverse("accounts:login")).text

    def test_signed_out(self, client):
        assert client.get(URL, {"q": "zebra"}).status_code == 302
