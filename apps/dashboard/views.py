"""Role-aware landing page.

Still the Phase 1 shell plus a few counts. The real content — task lists,
review queues, workload — arrives in Phase 5.
"""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from apps.accounts.models import Role, User
from apps.accounts.services import vacancies
from apps.core import policy
from apps.projects.models import Project


@login_required
@require_http_methods(["GET"])
def home(request):
    user = request.user
    context = {"role": user.role}

    if user.role in (Role.MANAGER, Role.DIRECTOR) or user.is_administrator:
        # Open registration only works if someone can see the new arrivals.
        # Without this count, sign-ups sit invisible and never get assigned
        # (references/architecture.md §6.1).
        context["unassigned_employee_count"] = User.objects.filter(
            role=Role.EMPLOYEE,
            is_active=True,
            email_verified_at__isnull=False,
        ).count()

    if user.role == Role.DIRECTOR:
        chain = user.reporting_chain_ids()
        context["team_managers"] = User.objects.filter(
            manager=user, role__in=[Role.MANAGER, Role.DIRECTOR]
        ).order_by("full_name")
        context["chain_size"] = len(chain)
        context["chain_projects"] = (
            Project.objects.visible_to(user).select_related("owner").order_by("code")
        )

    if policy.can_view_users(user):
        found = vacancies()
        context["vacancy_count"] = (
            found["orphaned_reports"].count() + found["orphaned_projects"].count()
        )

    return render(request, "dashboard/home.html", context)
