"""Project views.

Every one of these either runs through `@policy_required` or narrows with
`visible_to()`. There is no `Project.objects.get(pk=...)` anywhere in this
module, and there should never be.
"""

import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.core import policy
from apps.core.confirm import confirmation_page, is_confirmed
from apps.core.mixins import deny, policy_required
from apps.core.models import AuditAction, record_audit
from apps.tasks.models import Task

from .forms import (
    AssignmentSearchForm,
    MilestoneForm,
    ProjectAssignmentForm,
    ProjectForm,
    ProjectRepositoryForm,
    ProjectStatusForm,
)
from .models import (
    ASSIGNABLE_STATUSES,
    Project,
    ProjectAssignment,
    ProjectRepository,
    ProjectRole,
    ProjectStatus,
)
from .services import (
    MAX_ALLOCATION_PERCENT,
    assign_employee,
    change_owner,
    current_allocation,
    delete_project,
    project_rollup,
    unassign_employee,
)

logger = logging.getLogger("security")


@login_required
@require_http_methods(["GET"])
def project_list(request):
    """Projects the requester may see — which for a new employee is none."""
    search = AssignmentSearchForm(request.GET or None)
    projects = Project.objects.visible_to(request.user).select_related("owner")

    if search.is_valid():
        if q := search.cleaned_data.get("q"):
            from django.db.models import Q

            projects = projects.filter(Q(code__icontains=q) | Q(name__icontains=q))
        if status := search.cleaned_data.get("status"):
            projects = projects.filter(status=status)

    return render(
        request,
        "projects/project_list.html",
        {
            "projects": projects,
            "search": search,
            "can_create": policy.can_create_project(request.user),
        },
    )


@login_required
@policy_required(policy.can_view_project, model=Project)
@require_http_methods(["GET"])
def project_detail(request, project):
    # Narrowed independently of the project check: being able to see a project
    # says nothing about which of its tasks you may see (§6.1).
    tasks = list(
        Task.objects.visible_to(request.user).filter(project=project).select_related("milestone")
    )

    assignments = (
        project.active_assignments()
        .select_related("employee", "assigned_by")
        .order_by("employee__full_name")
    )

    return render(
        request,
        "projects/project_detail.html",
        {
            "project": project,
            "tasks": tasks,
            "assignments": assignments,
            "past_assignments": project.assignments.filter(
                unassigned_at__isnull=False
            ).select_related("employee"),
            "milestones": project.milestones.all(),
            "repositories": project.repositories.all(),
            "can_manage_repos": policy.can_manage_repositories(request.user, project),
            "rollup": project_rollup(project, tasks),
            "can_edit": policy.can_edit_project(request.user, project),
            "can_assign": policy.can_assign_project(request.user, project),
            "can_unassign": policy.can_unassign_project(request.user, project),
            "can_delete": policy.can_delete_project(request.user, project),
        },
    )


@login_required
@policy_required(policy.can_create_project)
@require_http_methods(["GET", "POST"])
def project_create(request):
    form = ProjectForm(request.POST or None, user=request.user)

    if request.method == "POST" and form.is_valid():
        project = form.save()
        messages.success(request, f"Created {project.code}.")
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/project_form.html", {"form": form, "project": None})


@login_required
@policy_required(policy.can_edit_project, model=Project)
@require_http_methods(["GET", "POST"])
def project_update(request, project):
    form = ProjectForm(request.POST or None, instance=project, user=request.user)

    if request.method == "POST" and form.is_valid():
        if form.owner_changing:
            new_owner = form.cleaned_data["owner"]
            if not is_confirmed(request):
                return confirmation_page(
                    request,
                    title=f"Hand {project.code} to {new_owner.full_name}?",
                    summary=(
                        f"{new_owner.full_name} becomes accountable for {project.code}, "
                        f"in place of {form.original_owner.full_name}."
                    ),
                    consequences=[
                        f"{form.original_owner.full_name} can no longer edit the project, "
                        "manage its team, or review its updates — unless they are senior "
                        "to the new owner.",
                        f"{new_owner.full_name} takes over all of that.",
                        "The team and every task stay exactly as they are.",
                    ],
                    action_label="Hand over project",
                    cancel_url=reverse("projects:detail", args=[project.pk]),
                )
            form.save()
            change_owner(project, new_owner, actor=request.user, request=request)
        else:
            form.save()
        messages.success(request, f"Updated {project.code}.")
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/project_form.html", {"form": form, "project": project})


@login_required
@policy_required(policy.can_assign_project, model=Project)
@require_http_methods(["GET", "POST"])
def project_assign(request, project):
    """Add someone to the team. All seven §7 checks apply."""
    form = ProjectAssignmentForm(request.POST or None, project=project, actor=request.user)

    if request.method == "POST" and form.is_valid():
        employee = form.cleaned_data["employee"]

        if not is_confirmed(request):
            # Assignment is the one thing that grants access (§6.1), so it is
            # confirmed the way a removal is.
            total = form.cleaned_data["allocation_total_after"]
            role = ProjectRole(form.cleaned_data["role_on_project"]).label
            return confirmation_page(
                request,
                title=f"Add {employee.full_name} to {project.code}?",
                summary=(
                    f"{employee.full_name} joins {project.code} as {role} "
                    f"at {form.cleaned_data['allocation_percent']}%."
                ),
                consequences=[
                    f"They can see {project.code} and its team straight away.",
                    "They see only the tasks you assign them, not the project's other work.",
                    f"Their total allocation becomes {total}%."
                    + (
                        " That is over capacity; your override and reason will be recorded."
                        if total > MAX_ALLOCATION_PERCENT
                        else ""
                    ),
                ],
                action_label="Add to project",
                cancel_url=reverse("projects:detail", args=[project.pk]),
                danger=False,
            )

        try:
            assign_employee(
                project=project,
                employee=employee,
                assigned_by=request.user,
                request=request,
                override_reason=(
                    form.cleaned_data["override_reason"]
                    if form.cleaned_data.get("override_allocation")
                    else ""
                ),
                role_on_project=form.cleaned_data["role_on_project"],
                allocation_percent=form.cleaned_data["allocation_percent"],
            )
        except IntegrityError:
            # The partial unique constraint fired: another manager assigned the
            # same person between this form rendering and its submission. Report
            # it as a message rather than a 500 — the outcome the user wanted
            # has in fact happened.
            logger.info("Assignment race on project %s for employee %s", project.pk, employee.pk)
            messages.warning(
                request,
                f"{employee.full_name} was already added to {project.code} by someone else.",
            )
        else:
            messages.success(request, f"{employee.full_name} added to {project.code}.")

        return redirect("projects:detail", pk=project.pk)

    # Built here rather than in the template: capacity is a per-employee query,
    # and a template filter doing it would run one per row invisibly.
    candidates = [
        {"employee": candidate, "allocated": current_allocation(candidate)}
        for candidate in form.fields["employee"].queryset
    ]

    return render(
        request,
        "projects/project_assign.html",
        {"form": form, "project": project, "candidates": candidates},
    )


@login_required
@require_http_methods(["POST"])
def project_unassign(request, pk, assignment_pk):
    """Remove someone from a team. POST only, soft, and audited."""
    project = get_object_or_404(Project.objects.all(), pk=pk)

    if not policy.can_unassign_project(request.user, project):
        deny(request, "can_unassign_project", project)

    assignment = get_object_or_404(
        ProjectAssignment.objects.filter(project=project), pk=assignment_pk
    )

    if assignment.is_active and not is_confirmed(request):
        name = assignment.employee.full_name
        open_tasks = Task.objects.filter(
            project=project,
            assignments__employee=assignment.employee,
            assignments__unassigned_at__isnull=True,
        ).count()
        return confirmation_page(
            request,
            title=f"Remove {name} from {project.code}?",
            summary=f"{name} comes off the {project.code} team.",
            consequences=[
                f"They lose access to {project.code} immediately.",
                f"They still hold {open_tasks} task{'s' if open_tasks != 1 else ''} here, "
                "which they will no longer be able to open — reassign them."
                if open_tasks
                else "",
                "Everything they already posted stays on the record.",
            ],
            action_label="Remove from project",
            cancel_url=reverse("projects:detail", args=[project.pk]),
        )

    if unassign_employee(assignment, actor=request.user, request=request):
        messages.success(
            request,
            f"{assignment.employee.full_name} removed from {project.code}. "
            "Their past updates stay on the record.",
        )
    else:
        messages.info(request, "That person had already been removed.")

    return redirect("projects:detail", pk=project.pk)


@login_required
@policy_required(policy.can_edit_project, model=Project)
@require_http_methods(["GET", "POST"])
def project_status(request, project):
    form = ProjectStatusForm(request.POST or None, project=project)

    if request.method == "POST" and form.is_valid():
        new_status = ProjectStatus(form.cleaned_data["status"])
        if new_status not in ASSIGNABLE_STATUSES and not is_confirmed(request):
            # On hold, completed, archived: the project stops taking people.
            return confirmation_page(
                request,
                title=f"Mark {project.code} as {new_status.label}?",
                summary=(
                    f"{project.code} moves from {project.get_status_display()} "
                    f"to {new_status.label}."
                ),
                consequences=[
                    "Nobody new can be added to the team while it is in this state.",
                    "You can change the status back later.",
                ],
                action_label=f"Mark as {new_status.label}",
                cancel_url=reverse("projects:detail", args=[project.pk]),
            )

        previous = project.get_status_display()
        project.status = form.cleaned_data["status"]
        project.save(update_fields=["status"])

        record_audit(
            AuditAction.PROJECT_STATUS_CHANGED,
            actor=request.user,
            target=project,
            request=request,
            field="status",
            previous=previous,
            new=project.get_status_display(),
        )
        messages.success(request, f"{project.code} is now {project.get_status_display()}.")
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/project_status.html", {"form": form, "project": project})


@login_required
@policy_required(policy.can_manage_repositories, model=Project)
@require_http_methods(["GET", "POST"])
def repository_add(request, project):
    form = ProjectRepositoryForm(request.POST or None, project=project, user=request.user)

    if request.method == "POST" and form.is_valid():
        repo = form.save()
        messages.success(request, f"Linked {repo.short_name}.")
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/repository_form.html", {"form": form, "project": project})


@login_required
@require_http_methods(["POST"])
def repository_delete(request, pk, repo_pk):
    project = get_object_or_404(Project.objects.all(), pk=pk)

    if not policy.can_manage_repositories(request.user, project):
        deny(request, "can_manage_repositories", project)

    repo = get_object_or_404(ProjectRepository.objects.filter(project=project), pk=repo_pk)
    name = repo.short_name

    if not is_confirmed(request):
        return confirmation_page(
            request,
            title=f"Unlink {name}?",
            summary=f"{name} is no longer linked to {project.code}.",
            consequences=[
                "Branch, compare, and pull-request links on this project's tasks stop "
                "pointing at it.",
                "Nothing in the repository itself changes — this app never touches it.",
            ],
            action_label="Unlink repository",
            cancel_url=reverse("projects:detail", args=[project.pk]),
        )

    repo.delete()
    record_audit(
        AuditAction.REPOSITORY_UNLINKED,
        actor=request.user,
        target=project,
        request=request,
        repo=name,
    )

    messages.info(request, f"Unlinked {name}.")
    return redirect("projects:detail", pk=project.pk)


@login_required
@policy_required(policy.can_delete_project, model=Project)
@require_http_methods(["POST"])
def project_delete(request, project):
    """Soft delete, behind a confirmation. An administrator can restore it."""
    if not is_confirmed(request):
        task_count = Task.objects.filter(project=project).count()
        members = project.active_assignments().count()
        return confirmation_page(
            request,
            title=f"Delete {project.code}?",
            summary=f"{project.code} · {project.name} is removed for everyone.",
            consequences=[
                f"Its {task_count} task{'s' if task_count != 1 else ''} go with it.",
                f"The {members} people on its team lose access immediately." if members else "",
                "Nothing is erased: an administrator can restore the project and its tasks.",
                "Consider archiving instead if the work is simply finished.",
            ],
            action_label="Delete project",
            cancel_url=reverse("projects:detail", args=[project.pk]),
        )

    code = project.code
    delete_project(project, actor=request.user, request=request)
    messages.success(request, f"Deleted {code}. An administrator can restore it.")
    return redirect("projects:list")


@login_required
@policy_required(policy.can_edit_project, model=Project)
@require_http_methods(["GET", "POST"])
def milestone_create(request, project):
    form = MilestoneForm(request.POST or None, project=project)

    if request.method == "POST" and form.is_valid():
        milestone = form.save(commit=False)
        milestone.project = project
        milestone.save()
        messages.success(request, f"Added milestone {milestone.name}.")
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/milestone_form.html", {"form": form, "project": project})
