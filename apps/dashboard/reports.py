"""The numbers behind /reports/: productivity, and work that needs a look.

Same two rules as the dashboards (services.py):

* **whose** — `report_people(viewer)`: a manager's direct reports, a director's
  whole line, everyone for an administrator;
* **what** — only rows the viewer could open: updates and tasks are narrowed by
  `visible_to(viewer)`. A manager's figure for a report who also works on
  someone else's project therefore leaves that project out — the page says so.

Every function is a fixed number of queries, whatever the team size.
"""

from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Max, OuterRef, Q, Subquery, Sum
from django.utils.timezone import now

from apps.accounts.models import Role, User
from apps.tasks.models import (
    CLOSED_STATUSES,
    Task,
    TaskAssignment,
    TaskBlock,
    TaskStatus,
    TaskUpdate,
    UpdateStatus,
)

from .services import team_for

#: Periods offered on the page, in days.
PERIODS = (7, 30, 90)
DEFAULT_PERIOD = 30
#: Rows per "needs a look" list; the total is always shown.
LIST_LIMIT = 50


def report_people(viewer):
    if viewer.role == Role.ADMIN or viewer.is_superuser:
        return User.objects.filter(is_active=True).exclude(role=Role.ADMIN)
    return team_for(viewer)


def productivity(viewer, people, days):
    """Per person, over the last `days`: updates submitted, hours, how reviews
    went, and when they last submitted anything. People with no updates are
    listed too — a zero is information."""
    since = now() - timedelta(days=days)
    visible = TaskUpdate.objects.visible_to(viewer).exclude(status=UpdateStatus.DRAFT)
    rows = (
        TaskUpdate.objects.filter(pk__in=visible.values("pk"), author__in=people)
        .filter(submitted_at__gte=since)
        .order_by()
        .values("author")
        .annotate(
            updates=Count("pk"),
            hours=Sum("hours_spent"),
            approved=Count("pk", filter=Q(status=UpdateStatus.APPROVED)),
            sent_back=Count("pk", filter=Q(status=UpdateStatus.CHANGES_REQUESTED)),
            waiting=Count("pk", filter=Q(status=UpdateStatus.SUBMITTED)),
        )
    )
    by_person = {r["author"]: r for r in rows}
    last = dict(
        TaskUpdate.objects.filter(pk__in=visible.values("pk"), author__in=people)
        .order_by()
        .values("author")
        .annotate(last=Max("submitted_at"))
        .values_list("author", "last")
    )

    result = []
    for person in people.order_by("full_name"):
        r = by_person.get(person.pk, {})
        decided = r.get("approved", 0) + r.get("sent_back", 0)
        result.append(
            {
                "person": person,
                "updates": r.get("updates", 0),
                "hours": r.get("hours") or 0,
                "approved": r.get("approved", 0),
                "sent_back": r.get("sent_back", 0),
                "waiting": r.get("waiting", 0),
                # None, not 0%, when nothing was decided: no reviews isn't a bad rate.
                "approval_rate": round(100 * r.get("approved", 0) / decided) if decided else None,
                "last_update": last.get(person.pk),
            }
        )
    return result


def overdue_tasks(viewer):
    today = now().date()
    tasks = (
        Task.objects.filter(pk__in=Task.objects.visible_to(viewer).values("pk"), due_date__lt=today)
        .exclude(status__in=CLOSED_STATUSES)
        .select_related("project")
        .prefetch_related("assignments__employee")
        .order_by("due_date", "title")
    )
    total = tasks.count()
    rows = [
        {
            "task": t,
            "days": (today - t.due_date).days,
            "holders": [a.employee for a in t.assignments.all() if a.unassigned_at is None],
        }
        for t in tasks[:LIST_LIMIT]
    ]
    return {"total": total, "rows": rows}


def open_waits(viewer):
    """What work is waiting on, longest wait first."""
    blocks = (
        TaskBlock.objects.filter(
            resolved_at__isnull=True,
            task__in=Task.objects.visible_to(viewer).values("pk"),
        )
        .select_related("task__project", "raised_by")
        .order_by("raised_at")
    )
    total = blocks.count()
    current = now()
    rows = [{"block": b, "days": (current - b.raised_at).days} for b in blocks[:LIST_LIMIT]]
    return {"total": total, "rows": rows}


def gone_quiet(viewer, people):
    """In-progress work whose holder hasn't submitted an update on it for
    STALE_UPDATE_DAYS — counted from their last update there, or from when they
    were given it. The same rule as the reminder job (tasks/tasks.py)."""
    cutoff = now() - timedelta(days=settings.STALE_UPDATE_DAYS)
    last_update = (
        TaskUpdate.objects.filter(task=OuterRef("task"), author=OuterRef("employee"))
        .exclude(status=UpdateStatus.DRAFT)
        .order_by()
        .values("task")
        .annotate(last=Max("submitted_at"))
        .values("last")
    )
    assignments = (
        TaskAssignment.objects.active()
        .filter(
            employee__in=people,
            task__in=Task.objects.visible_to(viewer).values("pk"),
            task__status=TaskStatus.IN_PROGRESS,
        )
        .annotate(last_update=Subquery(last_update))
        .select_related("task__project", "employee")
    )
    current = now()
    rows = []
    for a in assignments:
        since = max(filter(None, [a.assigned_at, a.last_update]))
        if since <= cutoff:
            rows.append({"assignment": a, "days": (current - since).days})
    rows.sort(key=lambda r: -r["days"])
    return {"total": len(rows), "rows": rows[:LIST_LIMIT]}
