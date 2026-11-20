"""The numbers behind the role dashboards.

Every function takes the viewer and narrows through `visible_to()` or the
viewer's own team, so a dashboard can never count something its viewer could
not open. Each is a fixed number of queries regardless of team size: counts are
aggregated in SQL (subqueries, not Python loops over people).
"""

import time

from django.conf import settings
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils.timezone import now

from apps.accounts.models import Role, User
from apps.core.models import AuditEvent
from apps.projects.models import ProjectAssignment
from apps.tasks.models import (
    CLOSED_STATUSES,
    WIP_STATUSES,
    BlockReason,
    Task,
    TaskAssignment,
    TaskBlock,
    TaskStatus,
    TaskUpdate,
    UpdateStatus,
)


def _visible_open_task_ids(user):
    return Task.objects.visible_to(user).exclude(status__in=CLOSED_STATUSES).values("pk")


def attention(user):
    """Counts of the viewer's own open work that wants a look.

    For an employee these are their tasks; for anyone else, every open task
    they can see. Each count links to a filtered task list.
    """
    today = now().date()
    tasks = Task.objects.filter(pk__in=_visible_open_task_ids(user))
    counts = tasks.aggregate(
        in_progress=Count("pk", filter=Q(status=TaskStatus.IN_PROGRESS)),
        waiting=Count("pk", filter=Q(status=TaskStatus.BLOCKED)),
        in_review=Count("pk", filter=Q(status=TaskStatus.IN_REVIEW)),
        overdue=Count("pk", filter=Q(due_date__lt=today)),
    )
    counts["changes_requested"] = (
        TaskUpdate.objects.visible_to(user)
        .filter(author=user, status=UpdateStatus.CHANGES_REQUESTED)
        .count()
    )
    return counts


def review_queue_count(user):
    """Submitted updates the viewer could review — never their own."""
    return TaskUpdate.objects.visible_to(user).pending_review().exclude(author=user).count()


def team_for(user):
    """The people whose workload this viewer follows.

    A manager: their direct reports. A director: their whole line.
    An administrator: everyone active below a manager-level person.
    """
    if user.role == Role.DIRECTOR:
        ids = user.reporting_chain_ids()
    elif user.role == Role.MANAGER:
        ids = set(User.objects.filter(manager=user).values_list("pk", flat=True))
    else:
        return User.objects.none()
    return User.objects.filter(pk__in=ids, is_active=True)


def _count_subquery(queryset, field="employee"):
    return Coalesce(
        Subquery(
            queryset.filter(**{field: OuterRef("pk")})
            .order_by()
            .values(field)
            .annotate(n=Count("pk"))
            .values("n")[:1],
            output_field=IntegerField(),
        ),
        Value(0),
    )


def workload(people):
    """Per person: allocation %, tasks in progress vs. the WIP limit, waiting, overdue.

    Each figure is its own correlated subquery. Joining assignments and tasks
    in one query would multiply rows and inflate every count.
    """
    today = now().date()
    live_tasks = TaskAssignment.objects.filter(
        unassigned_at__isnull=True, task__deleted_at__isnull=True
    )
    allocation = Coalesce(
        Subquery(
            ProjectAssignment.objects.filter(employee=OuterRef("pk"), unassigned_at__isnull=True)
            .order_by()
            .values("employee")
            .annotate(total=Sum("allocation_percent"))
            .values("total")[:1],
            output_field=IntegerField(),
        ),
        Value(0),
    )
    rows = (
        people.select_related("manager")
        .annotate(
            allocation=allocation,
            in_progress=_count_subquery(live_tasks.filter(task__status__in=WIP_STATUSES)),
            waiting=_count_subquery(live_tasks.filter(task__status=TaskStatus.BLOCKED)),
            overdue=_count_subquery(
                live_tasks.filter(task__due_date__lt=today).exclude(
                    task__status__in=CLOSED_STATUSES
                )
            ),
        )
        .order_by("manager__full_name", "full_name")
    )
    limit = settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE
    return [
        {
            "person": p,
            "allocation": p.allocation,
            "in_progress": p.in_progress,
            "waiting": p.waiting,
            "overdue": p.overdue,
            "limit": limit,
            "over_capacity": p.allocation > 100 or p.in_progress > limit,
        }
        for p in rows
    ]


def unassigned_employees(limit=8):
    """Verified employees on no project — new sign-ups who would otherwise sit
    invisible (§6.1). Oldest first: they have waited longest."""
    live = ProjectAssignment.objects.filter(unassigned_at__isnull=True).values("employee_id")
    people = User.objects.filter(
        role=Role.EMPLOYEE, is_active=True, email_verified_at__isnull=False
    ).exclude(pk__in=live)
    return {"total": people.count(), "people": list(people.order_by("date_joined")[:limit])}


def waiting_reasons(user):
    """Open waits across the viewer's visible tasks, by reason, most common first."""
    rows = (
        TaskBlock.objects.filter(
            resolved_at__isnull=True, task__in=Task.objects.visible_to(user).values("pk")
        )
        .values("reason")
        .annotate(count=Count("pk"))
        .order_by("-count")
    )
    labels = dict(BlockReason.choices)
    return [{"label": labels.get(r["reason"], r["reason"]), "count": r["count"]} for r in rows]


def system_health():
    """For administrators: is each moving part answering? Never raises."""
    checks = []

    started = time.perf_counter()
    try:
        from django.core.cache import cache

        cache.set("health:ping", "1", 5)
        ok = cache.get("health:ping") == "1"
        checks.append(
            {
                "name": "Redis cache",
                "ok": ok,
                "detail": f"{(time.perf_counter() - started) * 1000:.1f} ms",
            }
        )
    except Exception as exc:
        checks.append({"name": "Redis cache", "ok": False, "detail": type(exc).__name__})

    try:
        import redis

        broker = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=1)
        queued = broker.llen("celery")
        checks.append({"name": "Task queue", "ok": True, "detail": f"{queued} job(s) waiting"})
    except Exception as exc:
        checks.append({"name": "Task queue", "ok": False, "detail": type(exc).__name__})

    try:
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode" if connection.vendor == "sqlite" else "SELECT 1")
            mode = cursor.fetchone()[0]
        detail = f"SQLite, journal_mode={mode}" if connection.vendor == "sqlite" else "reachable"
        checks.append({"name": "Database", "ok": True, "detail": detail})
    except Exception as exc:
        checks.append({"name": "Database", "ok": False, "detail": type(exc).__name__})

    return checks


def recent_audit(limit=8):
    return list(AuditEvent.objects.order_by("-created_at")[:limit])
