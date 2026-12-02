"""Attach, serve, and remove screenshots.

`screenshot_file` is the only way an image leaves the server: it asks the policy
first, then streams the file. There is deliberately no public MEDIA_URL route.
"""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.confirm import confirmation_page, is_confirmed
from apps.core.mixins import deny, policy_required

from .models import Screenshot, Subtask, TaskUpdate
from .screenshots import attach, remove


class AttachForm(forms.Form):
    caption = forms.CharField(max_length=255, required=False)


def _attach(request, *, update=None, subtask=None, back):
    """Attach every file in the upload. Each is checked on its own, so one bad
    file is reported by name without losing the good ones."""
    form = AttachForm(request.POST)
    files = request.FILES.getlist("image")
    if not files or not form.is_valid():
        messages.error(request, "Choose an image file to attach.")
        return redirect(back)

    attached = 0
    for upload in files:
        try:
            attach(
                upload,
                request.user,
                update=update,
                subtask=subtask,
                caption=form.cleaned_data["caption"],
                request=request,
            )
        except ValidationError as exc:
            # The name is the uploader's; it is only echoed back, escaped, to them.
            messages.error(request, f"{upload.name}: {' '.join(exc.messages)}")
        else:
            attached += 1
    if attached:
        messages.success(request, f"Attached {attached} screenshot{'' if attached == 1 else 's'}.")
    return redirect(back)


@login_required
@require_http_methods(["POST"])
def attach_to_update(request, pk):
    update = TaskUpdate.objects.filter(pk=pk).select_related("task").first()
    if update is None:
        raise Http404
    if not policy.can_attach_screenshot(request.user, update=update):
        deny(request, "can_attach_screenshot", update)
    return _attach(request, update=update, back=reverse("tasks:update_edit", args=[update.pk]))


@login_required
@require_http_methods(["POST"])
def attach_to_subtask(request, pk):
    subtask = Subtask.objects.filter(pk=pk).select_related("task__project").first()
    if subtask is None:
        raise Http404
    if not policy.can_attach_screenshot(request.user, subtask=subtask):
        deny(request, "can_attach_screenshot", subtask)
    return _attach(
        request, subtask=subtask, back=reverse("tasks:subtask_complete", args=[subtask.pk])
    )


@login_required
@policy_required(policy.can_view_screenshot, model=Screenshot)
@require_http_methods(["GET"])
def screenshot_file(request, shot, thumb=False):
    """Stream the image to someone allowed to see it.

    The thumbnail route falls back to the full image until the worker has made
    one, so a gallery never shows a broken picture while the job is queued.
    """
    use_thumb = thumb and bool(shot.thumbnail)
    field = shot.thumbnail if use_thumb else shot.image
    try:
        handle = field.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    extension = field.name.rsplit(".", 1)[-1]
    content_type = "image/webp" if use_thumb else shot.content_type
    response = FileResponse(handle, content_type=content_type or "application/octet-stream")
    response["Content-Disposition"] = f'inline; filename="screenshot-{shot.pk}.{extension}"'
    # Private evidence: browsers may cache it, shared caches may not.
    response["Cache-Control"] = "private, max-age=3600"
    # Even if a file were ever mis-typed, it can't run as a page.
    response["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; sandbox"
    return response


@login_required
@policy_required(policy.can_remove_screenshot, model=Screenshot)
@require_http_methods(["POST"])
def screenshot_remove(request, shot):
    back = (
        reverse("tasks:update_edit", args=[shot.update_id])
        if shot.update_id
        else reverse("tasks:subtask_complete", args=[shot.subtask_id])
    )
    if not is_confirmed(request):
        return confirmation_page(
            request,
            title="Remove this screenshot?",
            summary=shot.caption or "The screenshot is removed from this draft.",
            consequences=["The file is deleted. You can attach it again later if you need to."],
            action_label="Remove screenshot",
            cancel_url=back,
        )
    remove(shot, actor=request.user, request=request)
    messages.info(request, "Screenshot removed.")
    return redirect(back)
