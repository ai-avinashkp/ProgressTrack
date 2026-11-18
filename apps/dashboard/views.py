"""Role-aware landing page.

Phase 1 provides the shell and the empty state. The real content — task lists,
review queues, workload — arrives in Phase 5 once projects and tasks exist.
"""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from apps.accounts.models import Role, User


@login_required
@require_http_methods(["GET"])
def home(request):
    user = request.user
    context = {"role": user.role}

    if user.role == Role.MANAGER or user.is_administrator:
        # Open registration only works if someone can see the new arrivals.
        # Without this count, sign-ups sit invisible and never get assigned
        # (references/architecture.md §6.1).
        context["unassigned_employee_count"] = User.objects.filter(
            role=Role.EMPLOYEE,
            is_active=True,
            email_verified_at__isnull=False,
        ).count()

    return render(request, "dashboard/home.html", context)
