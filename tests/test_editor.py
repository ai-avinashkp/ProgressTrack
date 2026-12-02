"""Phase 6 step 4: editor, server-side preview, draft autosave, drag-and-drop uploads."""

import datetime
import io

import pytest
from django.contrib.staticfiles import finders
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.tasks.forms import UpdateForm
from apps.tasks.models import Screenshot, TaskStatus, TaskUpdate, UpdateStatus
from tests.factories import (
    CONFIRM,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def held(employee):
    task = TaskFactory(
        project=ProjectFactory(owner=ManagerFactory()), status=TaskStatus.IN_PROGRESS
    )
    assign_to_task(employee, task)
    return task


def fields(**overrides):
    data = {
        "body_md": "Half way **there**",
        "blockers_md": "",
        "work_date": "",
        "hours_spent": "1",
        "progress_percent": 30,
        "regression_reason": "",
    }
    data.update(overrides)
    return data


class TestPreview:
    def test_renders_through_the_sanitizer(self, client, employee):
        client.force_login(employee)

        response = client.post(
            reverse("tasks:markdown_preview"),
            {"text": "**ok** [x](javascript:alert(1)) <script>alert(1)</script>"},
        )
        body = response.content.decode()

        assert response["Content-Type"].startswith("text/html")
        assert "<strong>ok</strong>" in body
        assert "<script" not in body and 'href="javascript:' not in body

    def test_requires_sign_in(self, client):
        assert client.post(reverse("tasks:markdown_preview"), {"text": "x"}).status_code == 302

    def test_refuses_huge_input(self, client, employee):
        client.force_login(employee)

        response = client.post(reverse("tasks:markdown_preview"), {"text": "x" * 50_001})

        assert response.status_code == 413

    def test_post_only(self, client, employee):
        client.force_login(employee)

        assert client.get(reverse("tasks:markdown_preview")).status_code == 405


class TestAutosave:
    def url(self, task):
        return reverse("tasks:update_autosave", args=[task.pk])

    def test_first_save_creates_the_draft_and_returns_its_url(self, client, employee, held):
        client.force_login(employee)

        data = client.post(self.url(held), fields()).json()

        draft = TaskUpdate.objects.get(task=held)
        assert data["saved"] is True
        assert data["edit_url"] == reverse("tasks:update_edit", args=[draft.pk])
        assert draft.status == UpdateStatus.DRAFT

    def test_later_saves_update_the_same_draft(self, client, employee, held):
        client.force_login(employee)
        client.post(self.url(held), fields())

        client.post(self.url(held), fields(body_md="Nearly done"))

        assert TaskUpdate.objects.filter(task=held).count() == 1
        assert TaskUpdate.objects.get(task=held).body_md == "Nearly done"

    def test_autosave_never_submits(self, client, employee, held):
        client.force_login(employee)

        client.post(self.url(held), {**fields(), "intent": "submit", **CONFIRM})

        assert TaskUpdate.objects.get(task=held).status == UpdateStatus.DRAFT

    def test_invalid_input_is_reported_not_saved(self, client, employee, held):
        client.force_login(employee)
        tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()

        response = client.post(self.url(held), fields(work_date=tomorrow))

        assert response.status_code == 400
        assert "work_date" in response.json()["errors"]
        assert not TaskUpdate.objects.exists()

    def test_only_the_assignee(self, client, held):
        client.force_login(UserFactory())

        assert client.post(self.url(held), fields()).status_code == 403

    def test_a_submit_from_the_new_page_after_autosave_lands_in_the_draft(
        self, client, employee, held
    ):
        """The page was opened before the draft existed; its POST must not be lost."""
        client.force_login(employee)
        client.post(self.url(held), fields())

        client.post(
            reverse("tasks:update_create", args=[held.pk]),
            {**fields(body_md="Final words"), "intent": "submit", **CONFIRM},
        )

        update = TaskUpdate.objects.get(task=held)
        assert update.status == UpdateStatus.SUBMITTED
        assert update.body_md == "Final words"


class TestEditorWiring:
    def test_markdown_fields_are_marked_for_the_editor(self, employee, held):
        form = UpdateForm(task=held, author=employee)

        attrs = form.fields["body_md"].widget.attrs
        assert "data-markdown-editor" in attrs
        assert str(attrs["data-preview-url"]) == reverse("tasks:markdown_preview")
        assert "data-markdown-editor" not in form.fields["regression_reason"].widget.attrs

    def test_compose_page_loads_the_editor_and_autosave(self, client, employee, held):
        client.force_login(employee)

        body = client.get(reverse("tasks:update_create", args=[held.pk])).content.decode()

        assert "vendor/easymde-2.18.0.min.js" in body and "js/editor.js" in body
        assert f'data-autosave-url="{reverse("tasks:update_autosave", args=[held.pk])}"' in body

    def test_other_pages_do_not_load_the_editor(self, client, employee):
        client.force_login(employee)

        assert "easymde" not in client.get(reverse("dashboard:home")).content.decode()

    def test_editor_is_configured_to_stay_on_this_site(self):
        with open(finders.find("js/editor.js"), encoding="utf-8") as fh:
            source = fh.read()

        assert "autoDownloadFontAwesome: false" in source
        assert "spellChecker: false" in source
        assert finders.find("vendor/easymde-2.18.0.min.js")
        assert finders.find("vendor/easymde-2.18.0.min.css")


class TestMultipleUploads:
    @pytest.fixture(autouse=True)
    def _media(self, settings, tmp_path):
        settings.MEDIA_ROOT = tmp_path

    def png(self, shade, name="s.png"):
        buffer = io.BytesIO()
        Image.new("RGB", (10, 10), (shade, shade, shade)).save(buffer, format="PNG")
        return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")

    def test_several_files_at_once_and_bad_ones_reported_by_name(self, client, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        client.force_login(employee)
        bad = SimpleUploadedFile("notes.png", b"plain text, not an image", content_type="image/png")

        response = client.post(
            reverse("tasks:attach_update", args=[draft.pk]),
            {"image": [self.png(10), self.png(20), bad]},
            follow=True,
        )
        body = response.content.decode()

        assert Screenshot.objects.filter(update=draft).count() == 2
        assert "Attached 2 screenshots" in body
        assert "notes.png: Only PNG, JPEG, or WebP" in body

    def test_no_file_chosen(self, client, employee, held):
        draft = TaskUpdateFactory(task=held, author=employee, status=UpdateStatus.DRAFT)
        client.force_login(employee)

        response = client.post(reverse("tasks:attach_update", args=[draft.pk]), {}, follow=True)

        assert "Choose an image file" in response.content.decode()
