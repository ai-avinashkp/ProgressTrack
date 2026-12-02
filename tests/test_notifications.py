"""Phase 8 step 2: notifications — who is told, once, and only them."""

import pytest
from django.urls import reverse

from apps.core import policy
from apps.notifications.models import Notification, Verb
from apps.notifications.services import notify, reviewers_for
from apps.notifications.tasks import notify_assignee, notify_author, notify_reviewers
from apps.reviews.models import ReviewDecision
from apps.reviews.services import decide
from apps.tasks.models import TaskStatus, UpdateStatus
from apps.tasks.services import assign_task, unassign_task
from apps.tasks.updates import submit
from tests.factories import (
    AdminFactory,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UnverifiedUserFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def org():
    director = DirectorFactory()
    manager = ManagerFactory(manager=director)
    employee = UserFactory(manager=manager)
    task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
    assign_to_task(employee, task)
    return {"director": director, "manager": manager, "employee": employee, "task": task}


def draft(task, author):
    return TaskUpdateFactory(task=task, author=author, status=UpdateStatus.DRAFT)


class TestSubmitted:
    def test_the_project_owner_is_told_and_emailed(
        self, org, mailbox, settings, django_capture_on_commit_callbacks
    ):
        settings.SITE_URL = "https://track.example"
        update = draft(org["task"], org["employee"])

        with django_capture_on_commit_callbacks(execute=True):
            submit(update, actor=org["employee"])

        n = Notification.objects.get()
        assert (n.recipient, n.verb, n.actor) == (
            org["manager"],
            Verb.UPDATE_SUBMITTED,
            org["employee"],
        )
        assert n.link == reverse("reviews:detail", args=[update.pk])
        assert n.emailed_at is not None
        assert len(mailbox) == 1
        assert mailbox[0].to == [org["manager"].email]
        assert f"https://track.example{n.link}" in mailbox[0].body

    def test_twice_is_once(self, org, mailbox):
        update = TaskUpdateFactory(task=org["task"], author=org["employee"])

        assert notify_reviewers.delay(str(update.pk)).get() == 1
        assert notify_reviewers.delay(str(update.pk)).get() == 0

        assert Notification.objects.count() == 1
        assert len(mailbox) == 1

    def test_already_reviewed_is_not_announced(self, org):
        update = TaskUpdateFactory(task=org["task"], author=org["employee"])
        decide(update, org["manager"], ReviewDecision.APPROVED)
        Notification.objects.all().delete()

        notify_reviewers.delay(str(update.pk))

        assert not Notification.objects.filter(verb=Verb.UPDATE_SUBMITTED).exists()

    def test_an_owners_own_update_goes_up_the_line(self, org):
        update = TaskUpdateFactory(task=org["task"], author=org["manager"])
        assert reviewers_for(update) == [org["director"]]

    def test_an_inactive_owner_is_skipped(self, org):
        org["manager"].is_active = False
        org["manager"].save()
        update = TaskUpdateFactory(task=org["task"], author=org["employee"])
        assert reviewers_for(update) == [org["director"]]

    def test_nobody_left_to_tell(self):
        lone = ManagerFactory()
        task = TaskFactory(project=ProjectFactory(owner=lone))
        update = TaskUpdateFactory(task=task, author=lone)
        assert reviewers_for(update) == []


class TestReviewed:
    @pytest.mark.parametrize(
        ("decision", "verb", "comment"),
        [
            (ReviewDecision.APPROVED, Verb.UPDATE_APPROVED, ""),
            (ReviewDecision.CHANGES_REQUESTED, Verb.CHANGES_REQUESTED, "Add tests."),
        ],
    )
    def test_the_author_is_told(
        self, org, decision, verb, comment, django_capture_on_commit_callbacks
    ):
        update = TaskUpdateFactory(task=org["task"], author=org["employee"])

        with django_capture_on_commit_callbacks(execute=True):
            review, _ = decide(update, org["manager"], decision, comment)

        n = Notification.objects.get(recipient=org["employee"])
        assert n.verb == verb
        assert n.link == reverse("tasks:detail", args=[org["task"].pk])
        # The comment itself stays on the page, behind its policy.
        assert "Add tests." not in n.message
        notify_author.delay(str(review.pk))
        assert Notification.objects.filter(recipient=org["employee"]).count() == 1

    def test_a_missing_review_is_a_no_op(self):
        assert notify_author.delay("00000000-0000-0000-0000-000000000000").get() == 0


class TestAssigned:
    def test_the_assignee_is_told(self, org, django_capture_on_commit_callbacks):
        other = UserFactory(manager=org["manager"])
        task = TaskFactory(project=org["task"].project)

        with django_capture_on_commit_callbacks(execute=True):
            assign_task(task, other, assigned_by=org["manager"])

        n = Notification.objects.get(recipient=other)
        assert n.verb == Verb.TASK_ASSIGNED
        assert n.actor == org["manager"]

    def test_taken_off_before_the_job_ran(self, org):
        other = UserFactory(manager=org["manager"])
        assignment = assign_task(TaskFactory(project=org["task"].project), other, org["manager"])
        unassign_task(assignment, actor=org["manager"])

        assert notify_assignee.delay(str(assignment.pk)).get() == 0
        assert not Notification.objects.exists()


class TestWhoReceives:
    def test_not_your_own_action(self, org):
        assert (
            notify(
                org["manager"],
                Verb.TASK_ASSIGNED,
                org["task"],
                message="m",
                link="/",
                actor=org["manager"],
            )
            is None
        )

    def test_not_inactive_or_unverified_people(self, org):
        gone = UserFactory(is_active=False)
        unverified = UnverifiedUserFactory()
        for person in (gone, unverified, None):
            assert notify(person, Verb.TASK_ASSIGNED, org["task"], message="m", link="/") is None
        assert not Notification.objects.exists()


def make(recipient, task, **kwargs):
    return notify(
        recipient,
        Verb.TASK_ASSIGNED,
        task,
        message=f"You were given “{task.title}”",
        link=reverse("tasks:detail", args=[task.pk]),
        **kwargs,
    )


class TestBell:
    def test_badge_counts_unread(self, client, org):
        make(org["employee"], org["task"])
        make(org["employee"], TaskFactory())
        client.force_login(org["employee"])

        page = client.get(reverse("dashboard:home"))

        assert page.context["unread_notifications"] == 2
        assert 'class="badge"' in page.text

    def test_no_badge_when_all_read(self, client, org):
        client.force_login(org["employee"])
        page = client.get(reverse("dashboard:home"))
        assert page.context["unread_notifications"] == 0
        assert 'class="badge"' not in page.text

    def test_anonymous_pages_have_no_bell(self, client):
        page = client.get(reverse("accounts:login"))
        assert "unread_notifications" not in page.context
        assert reverse("notifications:list") not in page.text

    def test_list_shows_only_your_own(self, client, org):
        mine = make(org["employee"], org["task"])
        make(org["manager"], TaskFactory(title="Someone else's"))
        client.force_login(org["employee"])

        page = client.get(reverse("notifications:list"))

        assert list(page.context["page_obj"]) == [mine]
        assert "Someone else" not in page.text

    def test_opening_marks_read_and_follows_the_link(self, client, org):
        n = make(org["employee"], org["task"])
        client.force_login(org["employee"])

        response = client.post(reverse("notifications:open", args=[n.pk]))

        assert response.status_code == 302
        assert response.url == reverse("tasks:detail", args=[org["task"].pk])
        n.refresh_from_db()
        assert n.read_at is not None

    def test_the_link_still_runs_the_page_policy(self, client, org):
        n = make(org["employee"], org["task"])
        org["employee"].task_assignments.update(unassigned_at="2026-01-01T00:00Z")
        client.force_login(org["employee"])

        followed = client.post(reverse("notifications:open", args=[n.pk]), follow=True)

        assert followed.status_code == 403

    def test_someone_elses_is_forbidden(self, client, org):
        n = make(org["employee"], org["task"])
        client.force_login(AdminFactory())

        assert client.post(reverse("notifications:open", args=[n.pk])).status_code == 403
        n.refresh_from_db()
        assert n.read_at is None

    def test_opening_needs_post(self, client, org):
        n = make(org["employee"], org["task"])
        client.force_login(org["employee"])
        assert client.get(reverse("notifications:open", args=[n.pk])).status_code == 405

    def test_an_offsite_link_is_never_followed(self, client, org):
        n = make(org["employee"], org["task"])
        Notification.objects.filter(pk=n.pk).update(link="//evil.example/x")
        client.force_login(org["employee"])

        response = client.post(reverse("notifications:open", args=[n.pk]))

        assert response.url == reverse("notifications:list")

    def test_mark_all_read(self, client, org):
        make(org["employee"], org["task"])
        make(org["employee"], TaskFactory())
        theirs = make(org["manager"], TaskFactory())
        client.force_login(org["employee"])

        client.post(reverse("notifications:mark_all_read"))

        assert not Notification.objects.for_user(org["employee"]).unread().exists()
        theirs.refresh_from_db()
        assert theirs.read_at is None


def test_policy(org):
    n = make(org["employee"], org["task"])
    assert policy.can_view_notification(org["employee"], n) is True
    assert policy.can_view_notification(org["manager"], n) is False
    org["employee"].is_active = False
    assert policy.can_view_notification(org["employee"], n) is False
