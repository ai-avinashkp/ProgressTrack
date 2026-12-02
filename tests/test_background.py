"""Phase 8 step 1: email and screenshot thumbnails run on the worker.

Tests run Celery eagerly (settings/test.py), so a job's side effects are
visible straight away. Each job is run twice to prove it is idempotent
(hard rule 7).
"""

import io
import smtplib

import pytest
from celery.exceptions import Retry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.core.tasks import send_email
from apps.tasks import screenshots
from apps.tasks.models import TaskStatus, UpdateStatus
from apps.tasks.tasks import THUMBNAIL_SIZE, process_screenshot
from tests.factories import (
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


class TestEmail:
    def test_sent_once_even_if_run_twice(self, mailbox):
        assert send_email.delay("Hi", "Body", "a@example.com").get() is True
        assert send_email.delay("Hi", "Body", "a@example.com").get() is False
        assert len(mailbox) == 1

    def test_a_different_message_is_not_a_duplicate(self, mailbox):
        send_email.delay("Hi", "Body one", "a@example.com")
        send_email.delay("Hi", "Body two", "a@example.com")
        send_email.delay("Hi", "Body one", "b@example.com")
        assert len(mailbox) == 3

    def test_a_failed_send_is_retried(self, mailbox, monkeypatch):
        from django.core import mail

        real = mail.send_mail
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise smtplib.SMTPServerDisconnected("gone")
            return real(*args, **kwargs)

        monkeypatch.setattr("apps.core.tasks.send_mail", flaky)
        with pytest.raises(Retry):  # eager mode surfaces the scheduled retry
            send_email.delay("Hi", "Body", "a@example.com")
        # The failure released the duplicate guard, so the retry really sends.
        assert send_email.delay("Hi", "Body", "a@example.com").get() is True

        assert len(calls) == 2
        assert len(mailbox) == 1

    def test_registration_mail_goes_through_the_worker(self, client, mailbox, monkeypatch):
        queued = []
        monkeypatch.setattr("apps.accounts.services.send_email.delay", lambda *a: queued.append(a))
        client.post(
            reverse("accounts:register"),
            {
                "email": "new.person@example.com",
                "full_name": "New Person",
                "password1": "A-long-Passw0rd!2026",
                "password2": "A-long-Passw0rd!2026",
            },
        )
        assert len(queued) == 1
        _subject, body, recipient = queued[0]
        assert recipient == "new.person@example.com"
        assert "/accounts/verify/" in body
        assert mailbox == []  # nothing sent from the request itself


def png(size=(1600, 900)):
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 120, 200)).save(buffer, format="PNG")
    return SimpleUploadedFile("shot.png", buffer.getvalue(), content_type="image/png")


@pytest.fixture
def draft(employee):
    task = TaskFactory(
        project=ProjectFactory(owner=ManagerFactory()), status=TaskStatus.IN_PROGRESS
    )
    assign_to_task(employee, task)
    return TaskUpdateFactory(task=task, author=employee, status=UpdateStatus.DRAFT)


def attach(draft, django_capture_on_commit_callbacks, size=(1600, 900)):
    with django_capture_on_commit_callbacks(execute=True):
        return screenshots.attach(png(size), draft.author, update=draft)


class TestThumbnails:
    def test_made_after_upload(self, draft, django_capture_on_commit_callbacks):
        shot = attach(draft, django_capture_on_commit_callbacks)

        shot.refresh_from_db()
        assert shot.is_processed
        with Image.open(shot.thumbnail.open("rb")) as thumb:
            assert thumb.format == "WEBP"
            assert max(thumb.size) == THUMBNAIL_SIZE
            assert thumb.size == (480, 270)  # aspect ratio kept

    def test_not_queued_until_commit(self, draft, django_capture_on_commit_callbacks):
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            shot = screenshots.attach(png(), draft.author, update=draft)
        assert len(callbacks) == 1
        shot.refresh_from_db()
        assert not shot.is_processed

    def test_small_images_are_not_enlarged(self, draft, django_capture_on_commit_callbacks):
        shot = attach(draft, django_capture_on_commit_callbacks, size=(200, 100))
        shot.refresh_from_db()
        with Image.open(shot.thumbnail.open("rb")) as thumb:
            assert thumb.size == (200, 100)

    def test_idempotent(self, draft, django_capture_on_commit_callbacks):
        shot = attach(draft, django_capture_on_commit_callbacks)
        shot.refresh_from_db()
        first = shot.thumbnail.name

        assert process_screenshot.delay(str(shot.pk)).get() == "already"
        shot.refresh_from_db()
        assert shot.thumbnail.name == first

    def test_a_removed_screenshot_is_skipped(self, draft):
        shot = screenshots.attach(png(), draft.author, update=draft)
        pk = str(shot.pk)
        screenshots.remove(shot, draft.author)
        assert process_screenshot.delay(pk).get() == "gone"

    def test_removing_deletes_the_thumbnail_file(self, draft, django_capture_on_commit_callbacks):
        shot = attach(draft, django_capture_on_commit_callbacks)
        shot.refresh_from_db()
        storage, name = shot.thumbnail.storage, shot.thumbnail.name
        assert storage.exists(name)

        screenshots.remove(shot, draft.author)

        assert not storage.exists(name)


class TestThumbnailServing:
    def test_served_to_the_author_as_webp(self, client, draft, django_capture_on_commit_callbacks):
        shot = attach(draft, django_capture_on_commit_callbacks)
        client.force_login(draft.author)

        response = client.get(reverse("tasks:screenshot_thumb", args=[shot.pk]))

        assert response.status_code == 200
        assert response["Content-Type"] == "image/webp"
        assert "sandbox" in response["Content-Security-Policy"]

    def test_falls_back_to_the_full_image_before_processing(self, client, draft):
        shot = screenshots.attach(png(), draft.author, update=draft)  # job never ran
        client.force_login(draft.author)

        response = client.get(reverse("tasks:screenshot_thumb", args=[shot.pk]))

        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_same_permission_as_the_full_image(
        self, client, draft, django_capture_on_commit_callbacks
    ):
        shot = attach(draft, django_capture_on_commit_callbacks)
        client.force_login(UserFactory())
        assert client.get(reverse("tasks:screenshot_thumb", args=[shot.pk])).status_code == 403

    def test_gallery_uses_thumbnails_and_links_the_original(
        self, client, draft, django_capture_on_commit_callbacks
    ):
        shot = attach(draft, django_capture_on_commit_callbacks)
        client.force_login(draft.author)

        page = client.get(reverse("tasks:update_edit", args=[draft.pk])).text

        assert f'src="{reverse("tasks:screenshot_thumb", args=[shot.pk])}"' in page
        assert f'href="{reverse("tasks:screenshot", args=[shot.pk])}"' in page
