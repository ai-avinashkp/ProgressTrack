"""Phase 6 step 3: screenshot uploads, cleaning, serving, and the evidence rules."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.core import policy
from apps.core.models import AuditAction, AuditEvent
from apps.tasks.models import Screenshot, TaskStatus, TaskUpdate, UpdateStatus
from tests.factories import (
    CONFIRM,
    ManagerFactory,
    ProjectFactory,
    SubtaskFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    """Uploads land in a throwaway folder, never in the repository."""
    settings.MEDIA_ROOT = tmp_path


def image_file(fmt="PNG", size=(40, 30), name=None, exif=None, color=(200, 30, 30)):
    buffer = io.BytesIO()
    image = Image.new("RGB", size, color)
    kwargs = {"exif": exif} if exif is not None else {}
    image.save(buffer, format=fmt, **kwargs)
    ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}[fmt]
    return SimpleUploadedFile(name or f"shot.{ext}", buffer.getvalue(), content_type=f"image/{ext}")


@pytest.fixture
def setup(employee):
    manager = ManagerFactory()
    task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
    assign_to_task(employee, task)
    draft = TaskUpdateFactory(
        task=task, author=employee, status=UpdateStatus.DRAFT, progress_percent=40
    )
    return {"task": task, "draft": draft, "manager": manager, "employee": employee}


def upload(client, draft, file, caption=""):
    return client.post(
        reverse("tasks:attach_update", args=[draft.pk]),
        {"image": file, "caption": caption},
        follow=True,
    )


class TestValidation:
    @pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
    def test_allowed_formats_are_attached(self, client, setup, fmt):
        client.force_login(setup["employee"])

        upload(client, setup["draft"], image_file(fmt))

        shot = Screenshot.objects.get(update=setup["draft"])
        assert shot.content_type == f"image/{fmt.lower()}"
        assert (shot.width, shot.height) == (40, 30)
        assert AuditEvent.objects.filter(action=AuditAction.SCREENSHOT_ATTACHED).exists()

    def test_an_exe_renamed_png_is_refused(self, client, setup):
        client.force_login(setup["employee"])
        fake = SimpleUploadedFile(
            "invoice.png", b"MZ\x90\x00" + b"\x00" * 200, content_type="image/png"
        )

        response = upload(client, setup["draft"], fake)

        assert "Only PNG, JPEG, or WebP" in response.content.decode()
        assert not Screenshot.objects.exists()

    def test_the_browser_content_type_is_ignored(self, client, setup):
        """A GIF announced as image/png is still a GIF."""
        buffer = io.BytesIO()
        Image.new("RGB", (5, 5)).save(buffer, format="GIF")
        client.force_login(setup["employee"])

        upload(client, setup["draft"], SimpleUploadedFile("x.png", buffer.getvalue(), "image/png"))

        assert not Screenshot.objects.exists()

    def test_a_valid_header_with_garbage_after_is_refused(self, client, setup):
        client.force_login(setup["employee"])
        broken = SimpleUploadedFile("x.png", b"\x89PNG\r\n\x1a\n" + b"not really a png" * 20)

        response = upload(client, setup["draft"], broken)

        assert "isn" in response.content.decode() and "readable image" in response.content.decode()
        assert not Screenshot.objects.exists()

    def test_oversized_files_are_refused_before_reading(self, client, setup, settings):
        settings.MAX_SCREENSHOT_BYTES = 100
        client.force_login(setup["employee"])

        response = upload(client, setup["draft"], image_file(size=(200, 200)))

        assert "larger than" in response.content.decode()

    def test_oversized_dimensions_are_refused(self, client, setup, settings):
        settings.MAX_SCREENSHOT_DIMENSION = 50
        client.force_login(setup["employee"])

        response = upload(client, setup["draft"], image_file(size=(60, 10)))

        assert "the limit is 50" in response.content.decode()

    def test_decompression_bombs_are_refused(self, client, setup, monkeypatch):
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
        client.force_login(setup["employee"])

        upload(client, setup["draft"], image_file(size=(40, 30)))

        assert not Screenshot.objects.exists()

    def test_metadata_is_stripped(self, client, setup):
        exif = Image.Exif()
        exif[0x010F] = "PhoneMaker"  # Make
        exif[0x0132] = "2026:01:01 09:00:00"  # DateTime
        client.force_login(setup["employee"])

        upload(client, setup["draft"], image_file("JPEG", exif=exif.tobytes()))

        shot = Screenshot.objects.get()
        with shot.image.open("rb") as handle, Image.open(handle) as stored:
            assert dict(stored.getexif()) == {}

    def test_the_uploaders_filename_is_never_used(self, client, setup):
        client.force_login(setup["employee"])

        upload(client, setup["draft"], image_file(name="../../etc/passwd.png"))

        name = Screenshot.objects.get().image.name
        assert "passwd" not in name and ".." not in name
        assert name.startswith(f"screenshots/{setup['task'].project.code}/")

    def test_the_same_image_twice_is_refused(self, client, setup):
        client.force_login(setup["employee"])
        upload(client, setup["draft"], image_file())

        response = upload(client, setup["draft"], image_file())

        assert "already attached" in response.content.decode()
        assert Screenshot.objects.count() == 1

    def test_at_most_n_per_update(self, client, setup, settings):
        settings.MAX_SCREENSHOTS_PER_UPDATE = 2
        client.force_login(setup["employee"])
        for shade in (10, 20):
            upload(client, setup["draft"], image_file(color=(shade, shade, shade)))

        response = upload(client, setup["draft"], image_file(color=(99, 99, 99)))

        assert "at most 2 screenshots" in response.content.decode()
        assert Screenshot.objects.count() == 2


class TestWhoMayAttach:
    def test_only_the_draft_author(self, client, setup):
        colleague = UserFactory()
        assign_to_task(colleague, setup["task"])
        client.force_login(colleague)

        response = client.post(
            reverse("tasks:attach_update", args=[setup["draft"].pk]), {"image": image_file()}
        )

        assert response.status_code == 403

    def test_never_to_a_submitted_update(self, client, setup):
        submitted = TaskUpdateFactory(
            task=setup["task"], author=setup["employee"], status=UpdateStatus.SUBMITTED
        )
        client.force_login(setup["employee"])

        response = client.post(
            reverse("tasks:attach_update", args=[submitted.pk]), {"image": image_file()}
        )

        assert response.status_code == 403

    def test_evidence_on_a_subtask(self, client, setup):
        subtask = SubtaskFactory(task=setup["task"])
        client.force_login(setup["employee"])

        client.post(reverse("tasks:attach_subtask", args=[subtask.pk]), {"image": image_file()})

        assert Screenshot.objects.get().subtask == subtask
        client.force_login(UserFactory())
        assert (
            client.post(
                reverse("tasks:attach_subtask", args=[subtask.pk]), {"image": image_file()}
            ).status_code
            == 403
        )

    def test_unknown_parents_404(self, client, employee):
        import uuid

        client.force_login(employee)

        assert client.post(reverse("tasks:attach_update", args=[uuid.uuid4()])).status_code == 404
        assert client.post(reverse("tasks:attach_subtask", args=[uuid.uuid4()])).status_code == 404


class TestServing:
    def attached(self, client, setup):
        client.force_login(setup["employee"])
        upload(client, setup["draft"], image_file())
        return Screenshot.objects.get()

    def test_the_author_sees_their_draft_screenshot(self, client, setup):
        shot = self.attached(client, setup)

        response = client.get(reverse("tasks:screenshot", args=[shot.pk]))

        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"
        assert "sandbox" in response["Content-Security-Policy"]
        assert response["Cache-Control"] == "private, max-age=3600"

    def test_draft_screenshots_are_private_like_the_draft(self, client, setup):
        shot = self.attached(client, setup)
        client.force_login(setup["manager"])

        assert client.get(reverse("tasks:screenshot", args=[shot.pk])).status_code == 403

    def test_visible_to_the_manager_once_submitted(self, client, setup):
        shot = self.attached(client, setup)
        TaskUpdate.objects.filter(pk=setup["draft"].pk).update(status=UpdateStatus.SUBMITTED)
        client.force_login(setup["manager"])

        assert client.get(reverse("tasks:screenshot", args=[shot.pk])).status_code == 200

    def test_strangers_never(self, client, setup):
        shot = self.attached(client, setup)
        TaskUpdate.objects.filter(pk=setup["draft"].pk).update(status=UpdateStatus.SUBMITTED)
        client.force_login(UserFactory())

        assert client.get(reverse("tasks:screenshot", args=[shot.pk])).status_code == 403

    def test_there_is_no_public_media_route(self, client, setup):
        shot = self.attached(client, setup)
        client.logout()

        assert client.get(f"/media/{shot.image.name}").status_code == 404

    def test_a_missing_file_is_a_404(self, client, setup):
        shot = self.attached(client, setup)
        shot.image.delete(save=False)

        assert client.get(reverse("tasks:screenshot", args=[shot.pk])).status_code == 404


class TestRemoving:
    def test_from_a_draft_after_confirming(self, client, setup):
        client.force_login(setup["employee"])
        upload(client, setup["draft"], image_file())
        shot = Screenshot.objects.get()
        url = reverse("tasks:screenshot_remove", args=[shot.pk])

        assert 'name="confirmed" value="1"' in client.post(url).content.decode()
        client.post(url, CONFIRM)

        assert not Screenshot.objects.exists()
        assert not shot.image.storage.exists(shot.image.name)

    def test_never_from_a_submitted_update(self, client, setup):
        client.force_login(setup["employee"])
        upload(client, setup["draft"], image_file())
        shot = Screenshot.objects.get()
        TaskUpdate.objects.filter(pk=setup["draft"].pk).update(status=UpdateStatus.SUBMITTED)

        response = client.post(reverse("tasks:screenshot_remove", args=[shot.pk]), CONFIRM)

        assert response.status_code == 403
        assert Screenshot.objects.exists()

    def test_from_a_subtask(self, client, setup):
        subtask = SubtaskFactory(task=setup["task"])
        client.force_login(setup["employee"])
        client.post(reverse("tasks:attach_subtask", args=[subtask.pk]), {"image": image_file()})
        shot = Screenshot.objects.get()

        response = client.post(reverse("tasks:screenshot_remove", args=[shot.pk]), CONFIRM)

        assert response.url == reverse("tasks:subtask_complete", args=[subtask.pk])
        assert not Screenshot.objects.exists()


class TestEvidenceRules:
    def submit(self, client, setup, progress):
        return client.post(
            reverse("tasks:update_edit", args=[setup["draft"].pk]),
            {
                "body_md": "Finished it.",
                "blockers_md": "",
                "work_date": "",
                "hours_spent": "2",
                "progress_percent": progress,
                "regression_reason": "",
                "intent": "submit",
                **CONFIRM,
            },
        )

    def test_100_percent_needs_a_screenshot(self, client, setup):
        client.force_login(setup["employee"])

        response = self.submit(client, setup, 100)

        assert "needs at least one screenshot" in response.content.decode()
        setup["draft"].refresh_from_db()
        assert setup["draft"].status == UpdateStatus.DRAFT

    def test_100_percent_with_a_screenshot_submits(self, client, setup):
        client.force_login(setup["employee"])
        upload(client, setup["draft"], image_file())

        self.submit(client, setup, 100)

        setup["draft"].refresh_from_db()
        assert setup["draft"].status == UpdateStatus.SUBMITTED

    def test_screenshots_show_in_the_timeline(self, client, setup):
        client.force_login(setup["employee"])
        upload(client, setup["draft"], image_file(), caption="The new login page")
        self.submit(client, setup, 100)
        client.force_login(setup["manager"])

        body = client.get(reverse("tasks:detail", args=[setup["task"].pk])).content.decode()

        shot = Screenshot.objects.get()
        assert reverse("tasks:screenshot", args=[shot.pk]) in body
        assert "The new login page" in body
        assert 'x-data="lightbox"' in body


class TestPolicies:
    def test_screenshot_policies_handle_none(self, employee):
        assert policy.can_view_screenshot(employee, None) is False
        assert policy.can_remove_screenshot(employee, None) is False

    def test_subtask_evidence_follows_the_subtask(self, client, setup):
        subtask = SubtaskFactory(task=setup["task"])
        client.force_login(setup["employee"])
        client.post(reverse("tasks:attach_subtask", args=[subtask.pk]), {"image": image_file()})
        shot = Screenshot.objects.get()

        assert client.get(reverse("tasks:screenshot", args=[shot.pk])).status_code == 200
        client.force_login(UserFactory())
        assert client.get(reverse("tasks:screenshot", args=[shot.pk])).status_code == 403
