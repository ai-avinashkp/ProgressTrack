"""Endpoints behind the Markdown editor (static/js/editor.js).

- preview: the editor's preview pane shows *our* rendering — markdown-it-py +
  nh3, the exact HTML that will be stored — instead of EasyMDE's built-in
  client-side renderer, so what you preview is what your manager will see and
  no second, unsanitized renderer runs in the browser.
- autosave: saves the author's draft every ~30 s while they type. Drafts only:
  autosave never submits, so none of the submission checks apply.
"""

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.utils.timezone import localtime
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.markdown import render_markdown
from apps.core.mixins import policy_required

from .forms import UpdateForm
from .models import Task
from .updates import open_draft, save_draft

#: Longest source the preview will render — a generous update, not a novel.
PREVIEW_MAX_CHARS = 50_000


@login_required
@require_http_methods(["POST"])
def markdown_preview(request):
    source = request.POST.get("text", "")
    if len(source) > PREVIEW_MAX_CHARS:
        return HttpResponse("Too long to preview.", status=413, content_type="text/plain")
    # render_markdown is the only producer of trusted HTML (hard rule 6).
    return HttpResponse(render_markdown(source), content_type="text/html; charset=utf-8")


@login_required
@policy_required(policy.can_create_update, model=Task)
@require_http_methods(["POST"])
def update_autosave(request, task):
    draft = open_draft(task, request.user)
    form = UpdateForm(
        request.POST,
        instance=draft,
        task=task,
        author=request.user,
        intent=UpdateForm.INTENT_DRAFT,
    )
    if not form.is_valid():
        return JsonResponse({"saved": False, "errors": form.errors}, status=400)
    saved, _created = save_draft(form, task, request.user)
    return JsonResponse(
        {
            "saved": True,
            "at": localtime(saved.updated_at).strftime("%H:%M"),
            "edit_url": reverse("tasks:update_edit", args=[saved.pk]),
        }
    )
