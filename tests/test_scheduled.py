"""Phase 8 step 3: the Celery beat jobs. Each runs twice to prove it is idempotent."""

import datetime
import os
import time

import pytest
from django.conf import settings as django_settings
from django.utils.timezone import now

from apps.accounts.models import EmailVerificationToken, PasswordResetToken
from apps.accounts.tasks import purge_expired_tokens
from apps.notifications.models import Notification, Verb
from apps.notifications.tasks import daily_digest
from apps.tasks.models import TaskStatus, UpdateStatus
from apps.tasks.tasks import cleanup_orphan_media, stale_update_reminder, sweep_overdue_tasks
from config.celery import app
from tests.factories import (
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

TODAY = datetime.date.today()


@pytest.fixture
def held():
    manager = ManagerFactory()
    employee = UserFactory(manager=manager)
    task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
    assignment = assign_to_task(employee, task)
    return {"manager": manager, "employee": employee, "task": task, "assignment": assignment}


def test_every_scheduled_job_is_a_registered_task():
    app.loader.import_default_modules()
    for entry in django_settings.CELERY_BEAT_SCHEDULE.values():
        assert entry["task"] in app.tasks, entry["task"]


class TestOverdue:
    def test_holder_and_owner_told_once(self, held):
        task = held["task"]
        task.due_date = TODAY - datetime.timedelta(days=1)
        task.save()

        assert sweep_overdue_tasks.delay().get() == 2
        assert sweep_overdue_tasks.delay().get() == 0

        told = set(
            Notification.objects.filter(verb=Verb.TASK_OVERDUE).values_list("recipient", flat=True)
        )
        assert told == {held["employee"].pk, held["manager"].pk}

    def test_a_new_due_date_that_also_passes_is_announced_again(self, held):
        task = held["task"]
        task.due_date = TODAY - datetime.timedelta(days=5)
        task.save()
        sweep_overdue_tasks.delay()
        task.due_date = TODAY - datetime.timedelta(days=1)
        task.save()

        assert sweep_overdue_tasks.delay().get() == 2

    @pytest.mark.parametrize("status", [TaskStatus.DONE, TaskStatus.CANCELLED])
    def test_closed_tasks_are_left_alone(self, held, status):
        task = held["task"]
        task.due_date = TODAY - datetime.timedelta(days=1)
        task.status = status
        task.save()
        assert sweep_overdue_tasks.delay().get() == 0

    def test_not_yet_due(self, held):
        held["task"].due_date = TODAY
        held["task"].save()
        assert sweep_overdue_tasks.delay().get() == 0


class TestStaleReminder:
    def quiet_for(self, held, days):
        held["assignment"].assigned_at = now() - datetime.timedelta(days=days)
        held["assignment"].save()

    def test_reminded_once_per_quiet_spell(self, held, settings):
        settings.STALE_UPDATE_DAYS = 3
        self.quiet_for(held, 5)

        assert stale_update_reminder.delay().get() == 1
        assert stale_update_reminder.delay().get() == 0
        n = Notification.objects.get(verb=Verb.UPDATE_REMINDER)
        assert n.recipient == held["employee"]
        assert "5 days" in n.message

    def test_a_recent_update_counts(self, held):
        self.quiet_for(held, 10)
        TaskUpdateFactory(
            task=held["task"], author=held["employee"], submitted_at=now() - datetime.timedelta(1)
        )
        assert stale_update_reminder.delay().get() == 0

    def test_a_draft_does_not_count(self, held):
        self.quiet_for(held, 10)
        TaskUpdateFactory(task=held["task"], author=held["employee"], status=UpdateStatus.DRAFT)
        assert stale_update_reminder.delay().get() == 1

    def test_a_new_silence_after_an_update_is_a_new_reminder(self, held):
        self.quiet_for(held, 20)
        stale_update_reminder.delay()
        TaskUpdateFactory(
            task=held["task"],
            author=held["employee"],
            submitted_at=now() - datetime.timedelta(days=8),
        )
        assert stale_update_reminder.delay().get() == 1
        assert Notification.objects.filter(verb=Verb.UPDATE_REMINDER).count() == 2

    @pytest.mark.parametrize("status", [TaskStatus.TODO, TaskStatus.BLOCKED, TaskStatus.IN_REVIEW])
    def test_only_work_in_progress(self, held, status):
        self.quiet_for(held, 10)
        held["task"].status = status
        held["task"].save()
        assert stale_update_reminder.delay().get() == 0

    def test_not_after_being_taken_off(self, held):
        self.quiet_for(held, 10)
        held["assignment"].unassigned_at = now()
        held["assignment"].save()
        assert stale_update_reminder.delay().get() == 0


class TestDigest:
    @pytest.fixture
    def at(self, monkeypatch):
        def set_clock(moment):
            monkeypatch.setattr("apps.notifications.tasks.now", lambda: moment)

        return set_clock

    def utc(self, *args):
        return datetime.datetime(*args, tzinfo=datetime.UTC)

    def test_sent_at_eight_local_time(self, held, mailbox, at, settings):
        settings.DIGEST_HOUR = 8
        held["manager"].timezone = "Asia/Kolkata"  # UTC+05:30
        held["manager"].save()
        TaskUpdateFactory(
            task=held["task"],
            author=held["employee"],
            submitted_at=self.utc(2026, 12, 1, 10, 0),  # 1 Dec, 15:30 local
        )

        at(self.utc(2026, 12, 2, 1, 30))  # 07:00 local
        assert daily_digest.delay().get() == 0
        at(self.utc(2026, 12, 2, 2, 30))  # 08:00 local
        assert daily_digest.delay().get() == 1
        assert daily_digest.delay().get() == 0  # once per local day

        body = mailbox[0].body
        assert mailbox[0].to == [held["manager"].email]
        assert held["employee"].full_name in body
        assert "Waiting for your review: 1" in body

    def test_quiet_days_send_nothing(self, held, mailbox, at):
        held["manager"].timezone = "UTC"
        held["manager"].save()
        at(self.utc(2026, 12, 2, 8, 0))
        assert daily_digest.delay().get() == 0
        assert mailbox == []

    def test_employees_get_no_digest(self, held, mailbox, at):
        held["employee"].timezone = "UTC"
        held["employee"].save()
        TaskUpdateFactory(task=held["task"], author=held["manager"])  # the manager's own work
        at(self.utc(2026, 12, 2, 8, 0))
        daily_digest.delay()
        assert all(m.to != [held["employee"].email] for m in mailbox)


class TestPurgeTokens:
    def test_old_used_and_expired_go_fresh_stay(self, employee):
        old = now() - datetime.timedelta(days=30)
        used_old, _ = EmailVerificationToken.issue(employee)
        EmailVerificationToken.objects.filter(pk=used_old.pk).update(used_at=old)
        expired_old, _ = PasswordResetToken.issue(employee)
        PasswordResetToken.objects.filter(pk=expired_old.pk).update(expires_at=old)
        fresh, _ = PasswordResetToken.issue(employee)

        assert purge_expired_tokens.delay().get() == 2
        assert purge_expired_tokens.delay().get() == 0
        assert list(PasswordResetToken.objects.all()) == [fresh]


class TestOrphanMedia:
    def write(self, root, name, age_hours):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        stamp = time.time() - age_hours * 3600
        os.utime(path, (stamp, stamp))
        return path

    def test_only_old_unreferenced_screenshot_files(self, settings, tmp_path, held):
        from apps.tasks.models import Screenshot

        settings.MEDIA_ROOT = tmp_path
        kept = self.write(tmp_path, "screenshots/P/t/2026/12/kept.png", 100)
        thumb = self.write(tmp_path, "thumbnails/kept.webp", 100)
        update = TaskUpdateFactory(task=held["task"], author=held["employee"])
        Screenshot.objects.create(
            update=update,
            image="screenshots/P/t/2026/12/kept.png",
            thumbnail="thumbnails/kept.webp",
        )
        orphan = self.write(tmp_path, "screenshots/P/t/2026/12/orphan.png", 100)
        in_flight = self.write(tmp_path, "screenshots/P/t/2026/12/new.png", 1)
        elsewhere = self.write(tmp_path, "other/old.txt", 1000)

        assert cleanup_orphan_media.delay().get() == 1
        assert cleanup_orphan_media.delay().get() == 0
        assert not orphan.exists()
        assert kept.exists() and thumb.exists() and in_flight.exists() and elsewhere.exists()
