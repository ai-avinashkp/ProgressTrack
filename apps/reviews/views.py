"""The review queue, the review page, and the employee's "sent back" list.

Each view runs its policy first. The review page is reachable only while the
update is waiting (policy.can_review_update), so a decided update cannot be
decided again from a stale tab — and the service re-checks inside the
transaction for the race between two reviewers.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.confirm import confirmation_page, is_confirmed
from apps.core.htmx import template_for
from apps.core.mixins import policy_required
from apps.tasks.models import TaskStatus, TaskUpdate
from apps.tasks.updates import timeline

from .forms import QueueFilterForm, ReviewForm
from .models import ReviewDecision
from .services import AlreadyReviewed, decide, filter_queue, review_queue, sent_back

QUEUE_PER_PAGE = 25


@login_required
@policy_required(policy.can_view_review_queue)
@require_http_methods(["GET"])
def queue(request):
    pending = review_queue(request.user)
    filters = QueueFilterForm(request.GET or None, queue=pending)

    matching = pending
    if filters.is_valid() and any(filters.cleaned_data.values()):
        cd = filters.cleaned_data
        matching = filter_queue(
            pending,
            project=cd.get("project"),
            author=cd.get("author"),
            older_than_days=cd.get("age"),
            q=cd.get("q") or "",
        )
    page = Paginator(matching, QUEUE_PER_PAGE).get_page(request.GET.get("page"))

    return render(
        request,
        template_for(request, "reviews/queue.html", "reviews/_queue_rows.html"),
        {
            "rows": list(page.object_list),
            "page_obj": page,
            "matching": page.paginator.count,
            "filters": filters,
            "total": pending.count(),
        },
    )


@login_required
@policy_required(policy.can_review_update, model=TaskUpdate)
@require_http_methods(["GET", "POST"])
def review_detail(request, update):
    task = update.task
    form = ReviewForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        decision = form.cleaned_data["decision"]
        comment = form.cleaned_data["comment_md"]

        if not is_confirmed(request):
            return _confirm(request, update, decision)

        try:
            _review, moved = decide(update, request.user, decision, comment, request=request)
        except AlreadyReviewed:
            messages.warning(request, "Someone else reviewed this update first.")
            return redirect("reviews:queue")

        if decision == ReviewDecision.APPROVED:
            task.refresh_from_db()
            text = f"Approved. “{task.title}” is at {task.progress_percent}%."
            if moved:
                text += " It's now ready for review — mark it Done when you're satisfied."
            messages.success(request, text)
        else:
            messages.info(
                request, "Sent back. They'll see your comment and reply with a new update."
            )
        return redirect("reviews:queue")

    context_updates = [
        e for e in timeline(request.user, task, limit=6) if e["update"].pk != update.pk
    ][:5]
    return render(
        request,
        "reviews/review_detail.html",
        {
            "update": update,
            "task": task,
            "form": form,
            "history": context_updates,
            "approve": ReviewDecision.APPROVED,
            "send_back": ReviewDecision.CHANGES_REQUESTED,
        },
    )


def _confirm(request, update, decision):
    task = update.task
    cancel = reverse("reviews:detail", args=[update.pk])
    if decision == ReviewDecision.APPROVED:
        will_finish = (
            not task.has_subtasks
            and update.progress_percent == 100
            and task.status not in {TaskStatus.IN_REVIEW, TaskStatus.DONE, TaskStatus.CANCELLED}
        )
        return confirmation_page(
            request,
            title="Approve this update?",
            summary=f"{update.author.full_name}'s update on “{task.title}” is accepted.",
            consequences=[
                "A decision is final: it can't be changed later.",
                "Subtasks keep counting this task's progress."
                if task.has_subtasks
                else f"The task's progress becomes {update.progress_percent}%.",
                "The task moves to “Ready for review”. Marking it Done stays a separate step."
                if will_finish
                else "",
            ],
            action_label="Approve",
            cancel_url=cancel,
            danger=False,
        )
    return confirmation_page(
        request,
        title="Send this update back?",
        summary=f"{update.author.full_name} is asked for changes on “{task.title}”.",
        consequences=[
            "A decision is final: it can't be changed later.",
            "Task progress does not move.",
            "They see your comment and answer with a new update; this one stays in the record.",
        ],
        action_label="Send back",
        cancel_url=cancel,
        danger=False,
    )


@login_required
@require_http_methods(["GET"])
def sent_back_list(request):
    """The signed-in user's own updates that are waiting on a reply."""
    return render(request, "reviews/sent_back.html", {"rows": list(sent_back(request.user))})
