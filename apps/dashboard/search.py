"""Global search across projects, tasks, and updates.

Each group starts from the model's `visible_to(viewer)`, so search can never
surface a row its page would 403 — the same guarantee as every list. Drafts
are left out (even your own: they have their own "continue your draft" link).

Every word must match somewhere in the row (AND across words, OR across
fields), case-insensitively. Text is matched against the Markdown source, but
snippets are shown from the sanitized `*_html` with tags stripped — a `*_md`
source never reaches the page (hard rule 6).

SQLite `LIKE` is a scan; fine at this size. Postgres full-text search is the
upgrade path if it ever isn't (references/architecture.md §5.6).
"""

from django.db.models import Q

from apps.projects.models import Project
from apps.tasks.models import Task, TaskUpdate, UpdateStatus

MIN_LENGTH = 2
MAX_WORDS = 6
PER_GROUP = 20


def words(query):
    return [w for w in (query or "").split() if w][:MAX_WORDS]


def _matching(terms, fields):
    condition = Q()
    for term in terms:
        any_field = Q()
        for field in fields:
            any_field |= Q(**{f"{field}__icontains": term})
        condition &= any_field
    return condition


def _group(queryset):
    return {"total": queryset.count(), "rows": list(queryset[:PER_GROUP])}


def search(viewer, query):
    terms = words(query)
    if not terms or len(" ".join(terms)) < MIN_LENGTH:
        return None

    projects = (
        Project.objects.filter(pk__in=Project.objects.visible_to(viewer).values("pk"))
        .filter(_matching(terms, ["code", "name", "description_md"]))
        .select_related("owner")
        .order_by("code")
    )
    tasks = (
        Task.objects.filter(pk__in=Task.objects.visible_to(viewer).values("pk"))
        .filter(_matching(terms, ["title", "description_md", "project__code", "project__name"]))
        .select_related("project")
        .order_by("-updated_at")
    )
    updates = (
        TaskUpdate.objects.filter(
            pk__in=TaskUpdate.objects.visible_to(viewer)
            .exclude(status=UpdateStatus.DRAFT)
            .values("pk")
        )
        .filter(_matching(terms, ["body_md", "blockers_md", "task__title", "author__full_name"]))
        .select_related("task__project", "author")
        .order_by("-submitted_at")
    )
    return {
        "projects": _group(projects),
        "tasks": _group(tasks),
        "updates": _group(updates),
    }
