"""Task views.

Same rule as the projects app: no bare `Task.objects.get(pk=...)` anywhere.
Everything goes through `@policy_required` or `visible_to()`.
"""

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.timezone import now
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.confirm import confirmation_page, is_confirmed
from apps.core.htmx import is_htmx, template_for
from apps.core.mixins import deny, policy_required
from apps.core.models import AuditAction, record_audit
from apps.projects.models import Project

from .forms import (
    ReopenTaskForm,
    SubtaskCompletionForm,
    SubtaskForm,
    TaskAssignmentForm,
    TaskBranchForm,
    TaskFilterForm,
    TaskForm,
    TaskStatusForm,
)
from .models import (
    CLOSED_STATUSES,
    WIP_STATUSES,
    Subtask,
    SubtaskStatus,
    Task,
    TaskAssignment,
    TaskStatus,
)
from .services import (
    active_task_count,
    allowed_transitions_for,
    assign_task,
    change_status,
    delete_task,
    group_by_status,
    needs_estimate,
    reopen_task,
    unassign_task,
    wip_limit,
)
from .updates import open_draft, timeline

logger = logging.getLogger("security")


@login_required
@require_http_methods(["GET"])
def my_tasks(request):
    """The employee's board: only work actually handed to them."""
    filters = TaskFilterForm(request.GET or None)
    tasks = (
        Task.objects.visible_to(request.user)
        .select_related("project", "milestone")
        .prefetch_related("assignments__employee")
    )

    show_closed = False
    if filters.is_valid():
        if q := filters.cleaned_data.get("q"):
            tasks = tasks.filter(Q(title__icontains=q) | Q(project__code__icontains=q))
        if status := filters.cleaned_data.get("status"):
            tasks = tasks.filter(status=status)
        if priority := filters.cleaned_data.get("priority"):
            tasks = tasks.filter(priority=priority)
        if filters.cleaned_data.get("overdue"):
            tasks = tasks.filter(due_date__lt=now().date()).exclude(status__in=CLOSED_STATUSES)
        show_closed = filters.cleaned_data.get("show_closed")

    if not show_closed and not (filters.is_valid() and filters.cleaned_data.get("status")):
        # Finished work is history; it should not be the first thing an employee
        # scrolls past every morning.
        tasks = tasks.exclude(status__in=CLOSED_STATUSES)

    task_list = list(tasks)

    return render(
        request,
        template_for(request, "tasks/my_tasks.html", "tasks/_board.html"),
        {
            "groups": group_by_status(task_list),
            "filters": filters,
            "total": len(task_list),
            "wip": active_task_count(request.user),
            "wip_limit": wip_limit(),
        },
    )


@login_required
@policy_required(policy.can_view_task, model=Task)
@require_http_methods(["GET"])
def task_detail(request, task):
    assignments = task.active_assignments().select_related("employee", "assigned_by")

    return render(
        request,
        "tasks/task_detail.html",
        {
            "task": task,
            "assignments": assignments,
            "past_assignments": task.assignments.filter(unassigned_at__isnull=False).select_related(
                "employee"
            ),
            "can_edit": policy.can_edit_task(request.user, task),
            "can_assign": policy.can_assign_task(request.user, task),
            "can_reopen": policy.can_reopen_task(request.user, task),
            "can_delete": policy.can_delete_task(request.user, task),
            "transitions": sorted(allowed_transitions_for(task, request.user)),
            "needs_estimate": needs_estimate(task),
            # Narrowed like every other list: never task.updates directly, which
            # would include other people's private drafts.
            "updates": timeline(request.user, task),
            "my_draft": open_draft(task, request.user),
            "can_write_update": policy.can_create_update(request.user, task),
            "subtasks": task.subtasks.select_related("completed_by", "created_by"),
            "can_manage_subtasks": policy.can_manage_subtasks(request.user, task),
            "can_work_subtasks": any(
                policy.can_work_subtask(request.user, s) for s in task.subtasks.all()[:1]
            )
            or (task.is_assigned_to(request.user) and not task.is_closed),
            "links": task.branch_links(),
            "current_block": task.current_block,
            "past_blocks": task.blocks.filter(resolved_at__isnull=False).select_related(
                "raised_by", "resolved_by"
            ),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def task_create(request, project_pk):
    project = get_object_or_404(Project.objects.all(), pk=project_pk)

    if not policy.can_create_task(request.user, project):
        deny(request, "can_create_task", project)

    form = TaskForm(request.POST or None, project=project, user=request.user)

    if request.method == "POST" and form.is_valid():
        task = form.save()
        if getattr(form, "warn_missing_estimate", False):
            messages.warning(
                request,
                f"{task.get_priority_display()} tasks need an estimate before "
                "anyone can be assigned. Add one when you know it.",
            )
        messages.success(request, f"Created “{task.title}”.")
        return redirect("tasks:detail", pk=task.pk)

    return render(request, "tasks/task_form.html", {"form": form, "project": project, "task": None})


@login_required
@policy_required(policy.can_edit_task, model=Task)
@require_http_methods(["GET", "POST"])
def task_update(request, task):
    form = TaskForm(request.POST or None, instance=task, user=request.user)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Task updated.")
        return redirect("tasks:detail", pk=task.pk)

    return render(
        request, "tasks/task_form.html", {"form": form, "project": task.project, "task": task}
    )


@login_required
@policy_required(policy.can_assign_task, model=Task)
@require_http_methods(["GET", "POST"])
def task_assign(request, task):
    form = TaskAssignmentForm(request.POST or None, task=task, actor=request.user)

    if request.method == "POST" and form.is_valid():
        employee = form.cleaned_data["employee"]

        if not is_confirmed(request):
            active_after = active_task_count(employee) + (1 if task.status in WIP_STATUSES else 0)
            return confirmation_page(
                request,
                title=f"Assign “{task.title}” to {employee.full_name}?",
                summary=f"{employee.full_name} takes on this task in {task.project.code}.",
                consequences=[
                    "They can open this task and post updates on it straight away.",
                    f"They will have {active_after} task{'s' if active_after != 1 else ''} "
                    f"in progress (limit {wip_limit()})."
                    + ("" if active_after <= wip_limit() else " Your override will be recorded."),
                ],
                action_label="Assign task",
                cancel_url=reverse("tasks:detail", args=[task.pk]),
                danger=False,
            )

        try:
            assign_task(
                task=task,
                employee=employee,
                assigned_by=request.user,
                request=request,
                override_reason=(
                    form.cleaned_data["override_reason"]
                    if form.cleaned_data.get("override_wip")
                    else ""
                ),
            )
        except IntegrityError:
            logger.info("Task assignment race on %s for %s", task.pk, employee.pk)
            messages.warning(request, f"{employee.full_name} already holds this task.")
        else:
            messages.success(request, f"Assigned to {employee.full_name}.")
        return redirect("tasks:detail", pk=task.pk)

    candidates = [
        {"employee": candidate, "wip": active_task_count(candidate)}
        for candidate in form.fields["employee"].queryset
    ]

    return render(
        request,
        "tasks/task_assign.html",
        {"form": form, "task": task, "candidates": candidates, "wip_limit": wip_limit()},
    )


@login_required
@require_http_methods(["POST"])
def task_unassign(request, pk, assignment_pk):
    task = get_object_or_404(Task.objects.all(), pk=pk)

    if not policy.can_assign_task(request.user, task):
        deny(request, "can_assign_task", task)

    assignment = get_object_or_404(TaskAssignment.objects.filter(task=task), pk=assignment_pk)

    if assignment.is_active and not is_confirmed(request):
        name = assignment.employee.full_name
        return confirmation_page(
            request,
            title=f"Take {name} off “{task.title}”?",
            summary=f"{name} stops holding this task.",
            consequences=[
                "They can no longer open it or post updates on it.",
                "They stay on the project team, and keep any other tasks.",
                "Their past updates stay on the record.",
            ],
            action_label="Take off task",
            cancel_url=reverse("tasks:detail", args=[task.pk]),
        )

    if unassign_task(assignment, actor=request.user, request=request):
        messages.success(
            request,
            f"{assignment.employee.full_name} taken off this task. "
            "Their updates stay on the record.",
        )
    else:
        messages.info(request, "They had already been taken off.")

    return redirect("tasks:detail", pk=task.pk)


@login_required
@policy_required(policy.can_change_task_status, model=Task)
@require_http_methods(["GET", "POST"])
def task_status(request, task):
    """Move a task across the board.

    The policy allows the assignee through; the form's choices are what stop an
    employee marking their own work Done.
    """
    form = TaskStatusForm(request.POST or None, task=task, user=request.user)

    if request.method == "POST" and form.is_valid():
        new_status = TaskStatus(form.cleaned_data["status"])
        if new_status in CLOSED_STATUSES and not is_confirmed(request):
            # Done and Cancelled both close the task: no new assignees, no status
            # changes, and only a manager's reopen brings it back.
            return confirmation_page(
                request,
                title=f"Mark “{task.title}” as {new_status.label}?",
                summary=f"The task moves from {task.get_status_display()} to {new_status.label}.",
                consequences=[
                    "It closes: nobody can be assigned to it and its status is frozen.",
                    "Cancelled tasks also stop accepting updates."
                    if new_status == TaskStatus.CANCELLED
                    else "",
                    "A manager can reopen it later, with a reason.",
                ],
                action_label=f"Mark as {new_status.label}",
                cancel_url=reverse("tasks:detail", args=[task.pk]),
                danger=new_status == TaskStatus.CANCELLED,
            )
        change_status(
            task,
            new_status,
            actor=request.user,
            request=request,
            block_reason=form.cleaned_data.get("reason", ""),
            block_note=form.cleaned_data.get("note", ""),
        )
        messages.success(request, f"Task is now {task.get_status_display()}.")
        return redirect("tasks:detail", pk=task.pk)

    # Fetched by HTMX into the task page's dialog: just the form. Its submit is
    # an ordinary POST to this view, so validation errors and the confirmation
    # step for Done / Cancelled behave exactly as on the full page.
    template = (
        "tasks/_status_form.html"
        if is_htmx(request) and request.method == "GET"
        else "tasks/task_status.html"
    )
    return render(request, template, {"form": form, "task": task})


# ---------------------------------------------------------------------------
# Subtasks
# ---------------------------------------------------------------------------


@login_required
@policy_required(policy.can_manage_subtasks, model=Task)
@require_http_methods(["GET", "POST"])
def subtask_create(request, task):
    form = SubtaskForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        subtask = form.save(commit=False)
        subtask.task = task
        subtask.created_by = request.user
        if not subtask.order:
            subtask.order = task.subtasks.count() + 1
        subtask.save()
        messages.success(request, f"Added “{subtask.title}”.")
        return redirect("tasks:detail", pk=task.pk)

    return render(request, "tasks/subtask_form.html", {"form": form, "task": task, "subtask": None})


@login_required
@require_http_methods(["GET", "POST"])
def subtask_update(request, pk):
    """Edit the manager's brief."""
    subtask = get_object_or_404(Subtask.objects.select_related("task__project"), pk=pk)

    if not policy.can_manage_subtasks(request.user, subtask.task):
        deny(request, "can_manage_subtasks", subtask)

    form = SubtaskForm(request.POST or None, instance=subtask)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Subtask updated.")
        return redirect("tasks:detail", pk=subtask.task.pk)

    return render(
        request,
        "tasks/subtask_form.html",
        {"form": form, "task": subtask.task, "subtask": subtask},
    )


@login_required
@require_http_methods(["GET", "POST"])
def subtask_complete(request, pk):
    """Write what was done, and optionally tick it off.

    This is also where the checkbox lands when there is no explanation yet: the
    POST from the checklist redirects here rather than silently refusing, so the
    employee is shown what is missing instead of wondering why nothing happened.
    """
    subtask = get_object_or_404(Subtask.objects.select_related("task__project"), pk=pk)

    if not policy.can_work_subtask(request.user, subtask):
        deny(request, "can_work_subtask", subtask)

    form = SubtaskCompletionForm(request.POST or None, instance=subtask)

    if request.method == "POST" and form.is_valid():
        subtask = form.save(commit=False)

        if form.cleaned_data["mark_done"]:
            subtask.status = SubtaskStatus.DONE
            subtask.completed_by = request.user
            subtask.completed_at = now()
        elif subtask.status == SubtaskStatus.TODO:
            # Writing about work implies it has started.
            subtask.status = SubtaskStatus.IN_PROGRESS

        subtask.save()  # signal recalculates Task.progress_percent

        record_audit(
            AuditAction.SUBTASK_COMPLETED if subtask.is_done else AuditAction.SUBTASK_UPDATED,
            actor=request.user,
            target=subtask,
            request=request,
            task=subtask.task.title,
            progress_after=subtask.task.progress_percent,
        )

        subtask.task.refresh_from_db()
        messages.success(
            request,
            f"Saved. {subtask.task.title} is now {subtask.task.progress_percent}% complete."
            if subtask.is_done
            else "Notes saved.",
        )
        return redirect("tasks:detail", pk=subtask.task.pk)

    return render(
        request,
        "tasks/subtask_complete.html",
        {
            "form": form,
            "subtask": subtask,
            "max_mb": settings.MAX_SCREENSHOT_BYTES // (1024 * 1024),
        },
    )


@login_required
@require_http_methods(["POST"])
def subtask_toggle(request, pk):
    """The checkbox.

    Ticking without an explanation is not refused — it redirects to the
    completion form, because "you must say what you did" is guidance, and a
    checkbox that silently does nothing is a bug report waiting to happen.
    """
    subtask = get_object_or_404(Subtask.objects.select_related("task__project"), pk=pk)

    if not policy.can_work_subtask(request.user, subtask):
        deny(request, "can_work_subtask", subtask)

    if subtask.is_done:
        subtask.reopen()
        record_audit(
            AuditAction.SUBTASK_REOPENED,
            actor=request.user,
            target=subtask,
            request=request,
            task=subtask.task.title,
        )
        subtask.task.refresh_from_db()
        messages.info(request, f"Reopened “{subtask.title}”.")
        return redirect("tasks:detail", pk=subtask.task.pk)

    if not subtask.is_documented:
        messages.info(request, "Say what you did and how, then it can be marked done.")
        return redirect("tasks:subtask_complete", pk=subtask.pk)

    subtask.mark_done(by=request.user)
    record_audit(
        AuditAction.SUBTASK_COMPLETED,
        actor=request.user,
        target=subtask,
        request=request,
        task=subtask.task.title,
        progress_after=subtask.task.progress_percent,
    )
    subtask.task.refresh_from_db()
    messages.success(
        request, f"Done. {subtask.task.title} is now {subtask.task.progress_percent}% complete."
    )
    return redirect("tasks:detail", pk=subtask.task.pk)


@login_required
@require_http_methods(["POST"])
def subtask_delete(request, pk):
    subtask = get_object_or_404(Subtask.objects.select_related("task__project"), pk=pk)

    if not policy.can_manage_subtasks(request.user, subtask.task):
        deny(request, "can_manage_subtasks", subtask)

    task = subtask.task

    if not is_confirmed(request):
        return confirmation_page(
            request,
            title=f"Remove “{subtask.title}”?",
            summary=f"The subtask comes off the checklist for “{task.title}”.",
            consequences=[
                "The task's progress is recounted without it.",
                "Any write-up on it is lost from view." if subtask.completion_md else "",
            ],
            action_label="Remove subtask",
            cancel_url=reverse("tasks:detail", args=[task.pk]),
        )

    subtask.delete()  # soft; the signal recalculates progress
    task.recalculate_progress()
    record_audit(
        AuditAction.SUBTASK_DELETED,
        actor=request.user,
        target=subtask,
        request=request,
        task=task.title,
    )
    messages.info(request, "Subtask removed.")
    return redirect("tasks:detail", pk=task.pk)


@login_required
@policy_required(policy.can_delete_task, model=Task)
@require_http_methods(["POST"])
def task_delete(request, task):
    """Soft delete, behind a confirmation. An administrator can restore it."""
    if not is_confirmed(request):
        holders = task.active_assignments().count()
        updates = task.updates.count()
        return confirmation_page(
            request,
            title=f"Delete “{task.title}”?",
            summary=f"The task is removed from {task.project.code} for everyone.",
            consequences=[
                f"The {holders} people holding it lose access." if holders else "",
                f"Its {updates} update{'s' if updates != 1 else ''} are hidden with it, not erased."
                if updates
                else "",
                "An administrator can restore it.",
                "Consider marking it Cancelled instead if the work was simply dropped.",
            ],
            action_label="Delete task",
            cancel_url=reverse("tasks:detail", args=[task.pk]),
        )

    project = task.project
    delete_task(task, actor=request.user, request=request)
    messages.success(request, f"Deleted “{task.title}”. An administrator can restore it.")
    return redirect("projects:detail", pk=project.pk)


@login_required
@policy_required(policy.can_edit_task, model=Task)
@require_http_methods(["GET", "POST"])
def task_branch(request, task):
    """Name the branch this task's work happens on."""
    form = TaskBranchForm(request.POST or None, instance=task)

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Branch updated.")
        return redirect("tasks:detail", pk=task.pk)

    return render(request, "tasks/task_branch.html", {"form": form, "task": task})


@login_required
@policy_required(policy.can_reopen_task, model=Task)
@require_http_methods(["GET", "POST"])
def task_reopen(request, task):
    form = ReopenTaskForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        reopen_task(task, actor=request.user, reason=form.cleaned_data["reason"], request=request)
        messages.success(request, "Task reopened and back in progress.")
        return redirect("tasks:detail", pk=task.pk)

    return render(request, "tasks/task_reopen.html", {"form": form, "task": task})
