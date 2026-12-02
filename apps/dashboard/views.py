"""The home page: every project you can see, at the top, then role-specific notes.

Projects are the way in. A project's page lists its tasks (only the ones you may
see), and a task's page carries a breadcrumb back: Projects > project > Tasks >
task. The nav bar no longer carries Projects / My tasks links — this page is
both. The full Phase 5 dashboard (review queue, workload) builds on it.
"""

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import StreamingHttpResponse
from django.shortcuts import render
from django.utils.timezone import now
from django.views.decorators.http import require_http_methods

from apps.accounts.models import Role, User
from apps.accounts.services import vacancies
from apps.core import policy
from apps.core.htmx import is_htmx
from apps.core.mixins import policy_required
from apps.core.models import AuditAction, record_audit
from apps.projects.forms import AssignmentSearchForm
from apps.projects.models import Project, ProjectAssignment
from apps.projects.progress import weighted_percent_by_project
from apps.tasks.models import CLOSED_STATUSES, Task, TaskStatus

from . import exports, reports, search
from . import services as dashboard

PROJECTS_PER_PAGE = 25


def _task_stats(user, projects):
    """Per-project numbers counted over the tasks `user` may see.

    Aggregated over a plain pk list rather than over visible_to() directly:
    that queryset joins assignments, and grouping across the join would count
    a task once per assignee.
    """
    visible_ids = Task.objects.visible_to(user).filter(project__in=projects).values("pk")
    visible = Task.objects.filter(pk__in=visible_ids)
    rows = visible.values("project_id").annotate(
        open=Count("pk", filter=~Q(status__in=CLOSED_STATUSES)),
        waiting=Count("pk", filter=Q(status=TaskStatus.BLOCKED)),
    )
    stats = {row["project_id"]: row for row in rows}
    for project_id, progress in weighted_percent_by_project(visible).items():
        stats.setdefault(project_id, {})["progress"] = progress["percent"]
    return stats


@login_required
@require_http_methods(["GET"])
def home(request):
    user = request.user

    search = AssignmentSearchForm(request.GET or None)
    projects = Project.objects.visible_to(user).select_related("owner").order_by("code")
    if search.is_valid():
        if q := search.cleaned_data.get("q"):
            projects = projects.filter(Q(code__icontains=q) | Q(name__icontains=q))
        if status := search.cleaned_data.get("status"):
            projects = projects.filter(status=status)

    # Paged before the stats, so progress is computed only for what's on screen.
    page = Paginator(projects, PROJECTS_PER_PAGE).get_page(request.GET.get("page"))
    projects = list(page.object_list)
    stats = _task_stats(user, projects)
    rows = [
        {
            "project": p,
            "progress": stats.get(p.pk, {}).get("progress", 0),
            "open": stats.get(p.pk, {}).get("open", 0),
            "waiting": stats.get(p.pk, {}).get("waiting", 0),
        }
        for p in projects
    ]

    context = {
        "rows": rows,
        "page_obj": page,
        "search": search,
        "searching": bool(request.GET),
        "can_create": policy.can_create_project(user),
        "can_view_reports": policy.can_view_reports(user),
    }

    if is_htmx(request):
        # Live search: only the list is swapped, so skip every other section.
        return render(request, "dashboard/_project_list.html", context)

    # Role sections below the project list. Each is a fixed number of queries.
    context["attention"] = dashboard.attention(user)
    if user.role != Role.EMPLOYEE:
        context["review_queue"] = dashboard.review_queue_count(user)
    if user.role in (Role.MANAGER, Role.DIRECTOR):
        context["workload"] = dashboard.workload(dashboard.team_for(user))
    if user.role == Role.DIRECTOR or user.is_administrator:
        context["waiting_reasons"] = dashboard.waiting_reasons(user)
    if policy.can_view_employee_directory(user):
        context["unassigned"] = dashboard.unassigned_employees()
    if user.is_administrator:
        context["health"] = dashboard.system_health()
        context["recent_audit"] = dashboard.recent_audit()

    if user.role in (Role.MANAGER, Role.DIRECTOR) or user.is_administrator:
        # Open registration only works if someone can see the new arrivals.
        # Without this count, sign-ups sit invisible and never get assigned
        # (references/architecture.md §6.1).
        context["unassigned_employee_count"] = (
            User.objects.filter(
                role=Role.EMPLOYEE,
                is_active=True,
                email_verified_at__isnull=False,
            )
            # On no project at all — the people who otherwise sit invisible.
            # An explicit subquery: excluding across the reverse relation
            # would also drop people with no assignment rows, since the outer
            # join gives them a NULL unassigned_at too.
            .exclude(
                pk__in=ProjectAssignment.objects.filter(unassigned_at__isnull=True).values(
                    "employee_id"
                )
            )
            .count()
        )

    if user.role == Role.DIRECTOR:
        context["team_managers"] = User.objects.filter(
            manager=user, role__in=[Role.MANAGER, Role.DIRECTOR]
        ).order_by("full_name")
        context["chain_size"] = len(user.reporting_chain_ids())

    if policy.can_view_users(user):
        found = vacancies()
        context["vacancy_count"] = (
            found["orphaned_reports"].count() + found["orphaned_projects"].count()
        )

    return render(request, "dashboard/home.html", context)


@login_required
@policy_required(policy.can_view_reports)
@require_http_methods(["GET"])
def report_page(request):
    user = request.user
    try:
        days = int(request.GET.get("days", reports.DEFAULT_PERIOD))
    except ValueError:
        days = reports.DEFAULT_PERIOD
    if days not in reports.PERIODS:
        days = reports.DEFAULT_PERIOD

    people = reports.report_people(user)
    return render(
        request,
        "dashboard/reports.html",
        {
            "days": days,
            "periods": reports.PERIODS,
            "productivity": reports.productivity(user, people, days),
            "workload": dashboard.workload(people),
            "overdue": reports.overdue_tasks(user),
            "waits": reports.open_waits(user),
            "quiet": reports.gone_quiet(user, people),
            "stale_days": settings.STALE_UPDATE_DAYS,
            "can_export": policy.can_export_updates(user),
            "export_periods": exports.PERIODS,
        },
    )


@login_required
@policy_required(policy.can_export_updates)
@require_http_methods(["GET"])
def export_updates(request):
    try:
        days = int(request.GET.get("days", exports.DEFAULT_PERIOD))
    except ValueError:
        days = exports.DEFAULT_PERIOD
    if days not in exports.PERIODS:
        days = exports.DEFAULT_PERIOD

    updates = exports.updates_for_export(request.user, days)
    record_audit(
        AuditAction.UPDATES_EXPORTED,
        actor=request.user,
        request=request,
        days=days,
        rows=updates.count(),
    )
    response = StreamingHttpResponse(
        exports.csv_lines(updates), content_type="text/csv; charset=utf-8"
    )
    filename = f"progresstrack-updates-{now().date().isoformat()}-{days}d.csv"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    # Evidence about people: never kept by a shared cache.
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_http_methods(["GET"])
def search_page(request):
    query = (request.GET.get("q") or "").strip()[:200]
    results = search.search(request.user, query)
    return render(
        request,
        "dashboard/search.html",
        {
            "query": query,
            "results": results,
            "too_short": bool(query) and results is None,
            "min_length": search.MIN_LENGTH,
            "per_group": search.PER_GROUP,
        },
    )
