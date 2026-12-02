"""Phase 7: reviewing updates.

What must hold: nobody reviews their own work, a send-back always says why, an
update is decided once, and approval moves progress only through
Task.recalculate_progress() — with Done left to the manager as its own step.
"""

import datetime

import pytest
from django.urls import reverse
from django.utils.timezone import now

from apps.core import policy
from apps.core.models import AuditAction, AuditEvent
from apps.reviews.models import ReviewDecision, UpdateReview
from apps.reviews.services import AlreadyReviewed, decide, review_queue, sent_back
from apps.tasks.models import (
    BlockReason,
    SubtaskStatus,
    TaskBlock,
    TaskStatus,
    TaskUpdate,
    UpdateStatus,
)
from tests.factories import (
    CONFIRM,
    AdminFactory,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    SubtaskFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

APPROVE = {"decision": ReviewDecision.APPROVED, "comment_md": ""}
SEND_BACK = {"decision": ReviewDecision.CHANGES_REQUESTED, "comment_md": "Add the test output."}


@pytest.fixture
def org():
    director = DirectorFactory()
    manager = ManagerFactory(manager=director)
    employee = UserFactory(manager=manager)
    task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
    assign_to_task(employee, task)
    return {"director": director, "manager": manager, "employee": employee, "task": task}


def submitted(task, author, progress=60, ago_days=0, **kwargs):
    return TaskUpdateFactory(
        task=task,
        author=author,
        progress_percent=progress,
        submitted_at=now() - datetime.timedelta(days=ago_days),
        **kwargs,
    )


def detail_url(update):
    return reverse("reviews:detail", args=[update.pk])


def review(client, user, update, data, confirm=True):
    client.force_login(user)
    return client.post(detail_url(update), {**data, **(CONFIRM if confirm else {})})


class TestWhoMayReview:
    def test_the_project_owner(self, client, org):
        update = submitted(org["task"], org["employee"])
        client.force_login(org["manager"])
        assert client.get(detail_url(update)).status_code == 200

    def test_the_director_above_the_owner(self, org):
        update = submitted(org["task"], org["employee"])
        assert policy.can_review_update(org["director"], update) is True
        assert update in review_queue(org["director"])

    def test_an_administrator(self, org):
        update = submitted(org["task"], org["employee"])
        admin = AdminFactory()
        assert policy.can_review_update(admin, update) is True

    def test_not_your_own_update(self, client, org):
        # A manager writing up their own work on their own project.
        update = submitted(org["task"], org["manager"])

        assert policy.can_review_update(org["manager"], update) is False
        assert update not in review_queue(org["manager"])
        client.force_login(org["manager"])
        assert client.get(detail_url(update)).status_code == 403
        assert review(client, org["manager"], update, APPROVE).status_code == 403
        assert not UpdateReview.objects.exists()

    def test_not_another_managers_project(self, client, org):
        update = submitted(org["task"], org["employee"])
        stranger = ManagerFactory()

        assert update not in review_queue(stranger)
        assert review(client, stranger, update, APPROVE).status_code == 403

    def test_not_an_employee(self, client, org):
        update = submitted(org["task"], org["employee"])
        colleague = UserFactory(manager=org["manager"])
        assign_to_task(colleague, org["task"])

        client.force_login(colleague)
        assert client.get(reverse("reviews:queue")).status_code == 403
        assert client.get(detail_url(update)).status_code == 403

    def test_drafts_are_never_reviewable(self, org):
        draft = TaskUpdateFactory(
            task=org["task"], author=org["employee"], status=UpdateStatus.DRAFT
        )
        assert policy.can_review_update(org["manager"], draft) is False
        assert draft not in review_queue(org["manager"])

    def test_queue_permission(self, org):
        inactive = ManagerFactory(is_active=False)
        assert policy.can_view_review_queue(org["manager"]) is True
        assert policy.can_view_review_queue(org["employee"]) is False
        assert policy.can_view_review_queue(inactive) is False


class TestApprove:
    def test_confirmation_first(self, client, org):
        update = submitted(org["task"], org["employee"])

        response = review(client, org["manager"], update, APPROVE, confirm=False)

        assert response.status_code == 200
        assert "Approve this update?" in response.text
        update.refresh_from_db()
        assert update.status == UpdateStatus.SUBMITTED
        assert not UpdateReview.objects.exists()

    def test_moves_progress_and_records(self, client, org):
        update = submitted(org["task"], org["employee"], progress=60)

        response = review(client, org["manager"], update, APPROVE)

        assert response.status_code == 302
        update.refresh_from_db()
        org["task"].refresh_from_db()
        assert update.status == UpdateStatus.APPROVED
        assert update.review.reviewer == org["manager"]
        assert org["task"].progress_percent == 60
        assert org["task"].status == TaskStatus.IN_PROGRESS
        event = AuditEvent.objects.get(action=AuditAction.UPDATE_REVIEWED)
        assert event.metadata["decision"] == ReviewDecision.APPROVED
        assert event.metadata["progress_after"] == 60

    def test_leaves_the_update_content_alone(self, client, org):
        update = submitted(org["task"], org["employee"])
        before = TaskUpdate.objects.values("body_md", "body_html", "progress_percent").get(
            pk=update.pk
        )

        review(client, org["manager"], update, APPROVE)

        after = TaskUpdate.objects.values("body_md", "body_html", "progress_percent").get(
            pk=update.pk
        )
        assert before == after

    def test_at_100_the_task_is_ready_for_review_not_done(self, client, org):
        update = submitted(org["task"], org["employee"], progress=100)

        review(client, org["manager"], update, APPROVE)

        org["task"].refresh_from_db()
        assert org["task"].progress_percent == 100
        assert org["task"].status == TaskStatus.IN_REVIEW  # Done stays a separate decision

    def test_at_100_a_waiting_task_stops_waiting(self, org):
        task = org["task"]
        task.status = TaskStatus.BLOCKED
        task.save()
        TaskBlock.objects.create(task=task, reason=BlockReason.ACCESS, raised_by=org["employee"])
        update = submitted(task, org["employee"], progress=100)

        decide(update, org["manager"], ReviewDecision.APPROVED)

        task.refresh_from_db()
        assert task.status == TaskStatus.IN_REVIEW
        assert task.current_block is None

    def test_a_closed_task_stays_closed(self, org):
        task = org["task"]
        update = submitted(task, org["employee"], progress=100)
        task.status = TaskStatus.CANCELLED
        task.save()

        decide(update, org["manager"], ReviewDecision.APPROVED)

        task.refresh_from_db()
        assert task.status == TaskStatus.CANCELLED

    def test_subtasks_keep_counting(self, org):
        task = org["task"]
        SubtaskFactory(task=task, status=SubtaskStatus.DONE, completion_md="Done it.")
        SubtaskFactory(task=task)
        task.refresh_from_db()
        assert task.progress_percent == 50
        update = submitted(task, org["employee"], progress=90)

        decide(update, org["manager"], ReviewDecision.APPROVED)

        task.refresh_from_db()
        assert task.progress_percent == 50


class TestSendBack:
    def test_needs_a_comment(self, client, org):
        update = submitted(org["task"], org["employee"])

        response = review(client, org["manager"], update, {**SEND_BACK, "comment_md": "   "})

        assert response.status_code == 200
        assert "Say what needs to change." in response.text
        update.refresh_from_db()
        assert update.status == UpdateStatus.SUBMITTED
        assert not UpdateReview.objects.exists()

    def test_progress_does_not_move(self, client, org):
        update = submitted(org["task"], org["employee"], progress=80)

        response = review(client, org["manager"], update, SEND_BACK)

        assert response.status_code == 302
        update.refresh_from_db()
        org["task"].refresh_from_db()
        assert update.status == UpdateStatus.CHANGES_REQUESTED
        assert org["task"].progress_percent == 0

    def test_comment_is_sanitized(self, org):
        update = submitted(org["task"], org["employee"])

        result, _ = decide(
            update,
            org["manager"],
            ReviewDecision.CHANGES_REQUESTED,
            "<script>alert(1)</script> **fix** [x](javascript:alert(1))",
        )

        assert "<script" not in result.comment_html
        assert "href" not in result.comment_html  # the link is refused, left as text
        assert "<strong>fix</strong>" in result.comment_html

    def test_the_employee_sees_it_and_answers(self, client, org):
        update = submitted(org["task"], org["employee"], ago_days=1)
        review(client, org["manager"], update, SEND_BACK)

        assert list(sent_back(org["employee"])) == [update]
        client.force_login(org["employee"])
        page = client.get(reverse("reviews:sent_back"))
        assert "Add the test output." in page.text
        task_page = client.get(reverse("tasks:detail", args=[org["task"].pk]))
        assert "Add the test output." in task_page.text
        assert client.get(reverse("dashboard:home")).context["attention"]["changes_requested"] == 1

        # A newer submitted update answers it; a draft does not.
        TaskUpdateFactory(task=org["task"], author=org["employee"], status=UpdateStatus.DRAFT)
        assert list(sent_back(org["employee"])) == [update]
        submitted(org["task"], org["employee"])
        assert list(sent_back(org["employee"])) == []

    def test_nobody_else_sees_your_sent_back_list(self, org):
        update = submitted(org["task"], org["employee"])
        decide(update, org["manager"], ReviewDecision.CHANGES_REQUESTED, "Redo.")
        assert list(sent_back(org["manager"])) == []


class TestDecidedOnce:
    def test_the_page_closes_after_a_decision(self, client, org):
        update = submitted(org["task"], org["employee"])
        review(client, org["manager"], update, APPROVE)

        assert client.get(detail_url(update)).status_code == 403
        assert review(client, org["director"], update, SEND_BACK).status_code == 403
        assert UpdateReview.objects.count() == 1

    def test_two_reviewers_racing(self, org):
        update = submitted(org["task"], org["employee"])
        stale = TaskUpdate.objects.get(pk=update.pk)
        decide(update, org["manager"], ReviewDecision.APPROVED)

        with pytest.raises(AlreadyReviewed):
            decide(stale, org["director"], ReviewDecision.CHANGES_REQUESTED, "No.")
        assert UpdateReview.objects.count() == 1

    def test_the_loser_is_told(self, client, org, monkeypatch):
        update = submitted(org["task"], org["employee"])

        def lost(*args, **kwargs):
            raise AlreadyReviewed

        monkeypatch.setattr("apps.reviews.views.decide", lost)
        response = review(client, org["manager"], update, APPROVE)
        assert response.status_code == 302
        assert response.url == reverse("reviews:queue")


class TestQueue:
    def test_oldest_first_and_filterable(self, client, org):
        task = org["task"]
        other_employee = UserFactory(manager=org["manager"])
        other_task = TaskFactory(
            project=ProjectFactory(owner=org["manager"]), title="Payments export"
        )
        assign_to_task(other_employee, other_task)
        old = submitted(task, org["employee"], ago_days=5)
        new = submitted(other_task, other_employee, ago_days=0)
        url = reverse("reviews:queue")
        client.force_login(org["manager"])

        assert client.get(url).context["rows"] == [old, new]
        assert client.get(url, {"project": other_task.project_id}).context["rows"] == [new]
        assert client.get(url, {"author": org["employee"].pk}).context["rows"] == [old]
        assert client.get(url, {"age": 3}).context["rows"] == [old]
        assert client.get(url, {"q": "payments"}).context["rows"] == [new]

    def test_filters_only_offer_what_you_can_see(self, client, org):
        submitted(org["task"], org["employee"])
        hidden = TaskFactory(project=ProjectFactory(owner=ManagerFactory()))
        submitted(hidden, UserFactory())
        client.force_login(org["manager"])

        filters = client.get(reverse("reviews:queue")).context["filters"]

        assert [v for v, _ in filters.fields["project"].choices if v] == [
            str(org["task"].project_id)
        ]
        response = client.get(reverse("reviews:queue"), {"project": hidden.project_id})
        assert response.context["rows"] == [*review_queue(org["manager"])]

    def test_htmx_gets_only_the_rows(self, client, org):
        submitted(org["task"], org["employee"])
        client.force_login(org["manager"])

        response = client.get(reverse("reviews:queue"), headers={"HX-Request": "true"})

        assert "<h1>" not in response.text
        assert "Review</a>" in response.text

    def test_empty_states(self, client, org):
        client.force_login(org["manager"])
        assert "Nothing to review." in client.get(reverse("reviews:queue")).text
        submitted(org["task"], org["employee"])
        assert "Nothing matches." in client.get(reverse("reviews:queue"), {"q": "zzz"}).text

    def test_dashboard_card_links_here(self, client, org):
        submitted(org["task"], org["employee"])
        client.force_login(org["manager"])
        page = client.get(reverse("dashboard:home"))
        assert page.context["review_queue"] == 1
        assert reverse("reviews:queue") in page.text

    def test_task_page_offers_review_to_reviewers_only(self, client, org):
        update = submitted(org["task"], org["employee"])
        task_url = reverse("tasks:detail", args=[org["task"].pk])

        client.force_login(org["manager"])
        assert detail_url(update) in client.get(task_url).text
        client.force_login(org["employee"])
        assert detail_url(update) not in client.get(task_url).text


def test_review_page_shows_context(client, org):
    earlier = submitted(org["task"], org["employee"], ago_days=2, body_md="Earlier **work**.")
    decide(earlier, org["manager"], ReviewDecision.APPROVED)
    update = submitted(org["task"], org["employee"], body_md="Latest work.")
    client.force_login(org["manager"])

    page = client.get(detail_url(update))

    assert "Latest work." in page.text
    assert "Earlier <strong>work</strong>." in page.text
    assert page.context["history"][0]["update"] == earlier


def test_the_full_loop(client, org):
    """Phase 7's bar: update → changes → re-update → approve → ready → Done."""
    task, manager, employee = org["task"], org["manager"], org["employee"]

    first = submitted(task, employee, progress=100, ago_days=1)
    review(client, manager, first, SEND_BACK)
    assert list(sent_back(employee)) == [first]

    second = submitted(task, employee, progress=100)
    assert list(sent_back(employee)) == []
    review(client, manager, second, APPROVE)
    task.refresh_from_db()
    assert (task.progress_percent, task.status) == (100, TaskStatus.IN_REVIEW)

    # Done is the manager's own, confirmed step — never a side effect of approval.
    client.force_login(manager)
    client.post(reverse("tasks:status", args=[task.pk]), {"status": TaskStatus.DONE, **CONFIRM})
    task.refresh_from_db()
    assert task.status == TaskStatus.DONE
