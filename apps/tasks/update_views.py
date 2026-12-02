"""Write, submit, read, and discard task updates.

Same rules as the rest of the app: every view runs a policy first, and nothing
is fetched with a bare get(). Submitting is permanent (hard rule 3), so it goes
through the confirmation step like any other one-way action.
"""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.confirm import confirmation_page, is_confirmed
from apps.core.mixins import deny, policy_required

from .forms import UpdateForm
from .models import Task, TaskUpdate
from .updates import discard_draft, last_approved_progress, open_draft, save_draft, submit


def _intent(request):
    return request.POST.get("intent") or UpdateForm.INTENT_DRAFT


def _compose(request, task, update):
    """Shared by "new" and "edit": save a draft, or submit after confirming."""
    form = UpdateForm(
        request.POST or None,
        instance=update,
        task=task,
        author=request.user,
        intent=_intent(request),
    )

    if request.method == "POST" and form.is_valid():
        if form.submitting:
            # Re-checked here rather than trusted from the page: the task may
            # have been cancelled, or the author taken off it, since it loaded.
            probe = update or TaskUpdate(task=task, author=request.user)
            if not policy.can_submit_update(request.user, probe):
                deny(request, "can_submit_update", task)

            if not is_confirmed(request):
                progress = (
                    task.progress_percent
                    if task.has_subtasks
                    else form.cleaned_data.get("progress_percent")
                )
                return confirmation_page(
                    request,
                    title="Submit this update?",
                    summary=f"Your update on “{task.title}” goes to your manager for review.",
                    consequences=[
                        "Once submitted it can't be edited or deleted — it becomes part of the "
                        "record. A correction is a new update.",
                        f"It reports {progress}% progress"
                        + (" (counted from subtasks)." if task.has_subtasks else ".")
                        + (
                            " That is lower than the last approved figure; your reason is included."
                            if form.cleaned_data.get("is_regression")
                            else ""
                        ),
                    ],
                    action_label="Submit update",
                    cancel_url=reverse("tasks:detail", args=[task.pk]),
                    danger=False,
                )

        saved, _created = save_draft(form, task, request.user)
        if form.submitting:
            submit(saved, actor=request.user, request=request)
            messages.success(request, "Update submitted. Your manager will review it.")
        else:
            messages.success(request, "Draft saved. Only you can see it until you submit it.")
        return redirect("tasks:detail", pk=task.pk)

    return render(
        request,
        "tasks/update_form.html",
        {
            "form": form,
            "task": task,
            "update": update,
            "floor": last_approved_progress(task),
            "can_submit": policy.can_create_update(request.user, task),
            "max_shots": settings.MAX_SCREENSHOTS_PER_UPDATE,
            "max_mb": settings.MAX_SCREENSHOT_BYTES // (1024 * 1024),
        },
    )


@login_required
@policy_required(policy.can_create_update, model=Task)
@require_http_methods(["GET", "POST"])
def update_create(request, task):
    draft = open_draft(task, request.user)
    if draft is not None and request.method == "GET":
        # One draft per person per task: keep writing the one you started.
        return redirect("tasks:update_edit", pk=draft.pk)
    # A POST lands here after autosave has already created the draft from this
    # page: write into that draft rather than redirecting the POST away.
    return _compose(request, task, draft)


@login_required
@policy_required(policy.can_edit_update, model=TaskUpdate)
@require_http_methods(["GET", "POST"])
def update_edit(request, update):
    return _compose(request, update.task, update)


@login_required
@policy_required(policy.can_view_update, model=TaskUpdate)
@require_http_methods(["GET"])
def update_detail(request, update):
    return render(
        request,
        "tasks/update_detail.html",
        {
            "update": update,
            "task": update.task,
            "can_edit": policy.can_edit_update(request.user, update),
        },
    )


@login_required
@policy_required(policy.can_delete_update, model=TaskUpdate)
@require_http_methods(["POST"])
def update_discard(request, update):
    task = update.task
    if not is_confirmed(request):
        return confirmation_page(
            request,
            title="Discard this draft?",
            summary=f"Your unsubmitted update on “{task.title}” is thrown away.",
            consequences=["Nobody else ever saw it; there is nothing to undo for anyone else."],
            action_label="Discard draft",
            cancel_url=reverse("tasks:update_edit", args=[update.pk]),
        )
    discard_draft(update, actor=request.user, request=request)
    messages.info(request, "Draft discarded.")
    return redirect("tasks:detail", pk=task.pk)
