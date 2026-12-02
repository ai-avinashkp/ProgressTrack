"""Project progress, weighted by task estimates.

A plain mean treats a two-hour task and a two-week task as equal halves of a
project. Here each task counts in proportion to its `estimated_hours`:

* a task **without** an estimate is weighted as the average estimated task in
  the same set — neither ignored nor allowed to dominate;
* with no estimates at all, every weight is equal: the plain mean;
* DONE counts as 100%, and CANCELLED tasks are left out — dropped work is
  neither done nor outstanding.

Always computed over the tasks the *viewer* may see (callers pass a queryset
narrowed by `visible_to`), so the figure agrees with the rows on the page.
That is also why it isn't cached: a shared per-project figure would be wrong
for an employee who sees only their own tasks, and the SQL path below is one
GROUP BY over indexed columns (references/todo.md, Phase 9).

Two implementations of one rule — SQL for lists of projects, Python for a
project page that already has its tasks loaded. A test holds them equal.
"""

from decimal import Decimal

from django.db.models import Case, Count, DecimalField, F, IntegerField, Q, Sum, Value, When
from django.db.models.functions import Coalesce

from apps.tasks.models import TaskStatus

ZERO = Value(Decimal(0), output_field=DecimalField(max_digits=12, decimal_places=2))


def _combine(*, counted, estimated, est_sum, weighted_sum, plain_sum):
    """The rule, from five sums. Returns (percent, estimated, counted)."""
    if not counted:
        return 0, 0, 0
    fallback = (est_sum / estimated) if estimated else Decimal(1)
    unestimated = counted - estimated
    total_weight = est_sum + fallback * unestimated
    if total_weight <= 0:  # every estimate is zero: fall back to the plain mean
        return round((weighted_sum + plain_sum) / counted), estimated, counted
    percent = (weighted_sum + fallback * plain_sum) / total_weight
    return round(percent), estimated, counted


def weighted_percent(tasks):
    """For loaded tasks. Returns {"percent", "estimated", "counted"}."""
    counted = estimated = 0
    est_sum = weighted_sum = plain_sum = Decimal(0)
    for task in tasks:
        if task.status == TaskStatus.CANCELLED:
            continue
        counted += 1
        progress = Decimal(100 if task.status == TaskStatus.DONE else task.progress_percent)
        if task.estimated_hours:
            estimated += 1
            est_sum += task.estimated_hours
            weighted_sum += progress * task.estimated_hours
        else:
            plain_sum += progress
    percent, estimated, counted = _combine(
        counted=counted,
        estimated=estimated,
        est_sum=est_sum,
        weighted_sum=weighted_sum,
        plain_sum=plain_sum,
    )
    return {"percent": percent, "estimated": estimated, "counted": counted}


def weighted_percent_by_project(tasks):
    """For a queryset of tasks (already narrowed to what the viewer may see).
    One query. Returns {project_id: {"percent", "estimated", "counted"}}."""
    money = DecimalField(max_digits=14, decimal_places=2)
    effective = Case(
        When(status=TaskStatus.DONE, then=Value(100)),
        default=F("progress_percent"),
        output_field=IntegerField(),
    )
    has_estimate = Q(estimated_hours__gt=0)
    # Spelled out, not ~has_estimate: NOT (NULL > 0) is NULL in SQL, which would
    # silently drop every unestimated task from the sum.
    no_estimate = Q(estimated_hours__isnull=True) | Q(estimated_hours__lte=0)
    rows = (
        tasks.exclude(status=TaskStatus.CANCELLED)
        .order_by()
        .values("project_id")
        .annotate(
            counted=Count("pk"),
            estimated=Count("pk", filter=has_estimate),
            est_sum=Coalesce(Sum("estimated_hours", filter=has_estimate), ZERO),
            weighted_sum=Coalesce(
                Sum(effective * F("estimated_hours"), filter=has_estimate, output_field=money),
                ZERO,
            ),
            plain_sum=Coalesce(Sum(effective, filter=no_estimate, output_field=money), ZERO),
        )
    )
    result = {}
    for row in rows:
        percent, estimated, counted = _combine(
            counted=row["counted"],
            estimated=row["estimated"],
            est_sum=Decimal(row["est_sum"]),
            weighted_sum=Decimal(row["weighted_sum"]),
            plain_sum=Decimal(row["plain_sum"]),
        )
        result[row["project_id"]] = {"percent": percent, "estimated": estimated, "counted": counted}
    return result
