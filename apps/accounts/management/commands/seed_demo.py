"""Populate a demo organization: 1 admin, 1 director over 2 managers, 6
employees, 2 projects with teams and a task board.

    uv run python manage.py seed_demo
    uv run python manage.py seed_demo --reset   # delete demo data first
    uv run python manage.py seed_demo --users-only

Idempotent: rerunning updates the existing records rather than duplicating them.

One employee (emp.silva) is deliberately left with no project at all, so the
zero-default-access empty state is visible without having to engineer it.
"""

import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.timezone import now

from apps.accounts.models import Profile, Role, User
from apps.projects.models import (
    Milestone,
    Project,
    ProjectAssignment,
    ProjectRepository,
    ProjectStatus,
)
from apps.tasks.models import (
    BlockReason,
    Priority,
    Subtask,
    SubtaskStatus,
    Task,
    TaskAssignment,
    TaskBlock,
    TaskStatus,
)

DEMO_DOMAIN = "epp.local"
DEMO_PASSWORD = "DemoPassw0rd!2026"  # noqa: S105  (fixture credential, dev only)

PEOPLE = [
    ("admin", "Ada Okonkwo", Role.ADMIN, "Platform Developer", None),
    ("director.mwangi", "Grace Mwangi", Role.DIRECTOR, "Head of Delivery", None),
    ("manager.rivera", "Sam Rivera", Role.MANAGER, "Delivery Manager", "director.mwangi"),
    ("manager.chen", "Wei Chen", Role.MANAGER, "Engineering Manager", "director.mwangi"),
    ("emp.patel", "Anjali Patel", Role.EMPLOYEE, "Backend Engineer", "manager.rivera"),
    ("emp.novak", "Petra Novak", Role.EMPLOYEE, "Frontend Engineer", "manager.rivera"),
    ("emp.silva", "Diego Silva", Role.EMPLOYEE, "QA Engineer", "manager.rivera"),
    ("emp.haddad", "Rana Haddad", Role.EMPLOYEE, "Backend Engineer", "manager.chen"),
    ("emp.olsen", "Mia Olsen", Role.EMPLOYEE, "Designer", "manager.chen"),
    ("emp.tanaka", "Ken Tanaka", Role.EMPLOYEE, "DevOps Engineer", "manager.chen"),
]

DEMO_PROJECT_PREFIX = "EPP-DEMO"

#: emp.silva appears on no team on purpose — see the module docstring.
PROJECTS = [
    {
        "code": f"{DEMO_PROJECT_PREFIX}-001",
        "name": "Customer Portal Rebuild",
        "description": (
            "Replace the legacy customer portal. Server-rendered, no SPA.\n\n"
            "Priorities: authentication, billing history, support tickets."
        ),
        "status": ProjectStatus.ACTIVE,
        "owner": "manager.rivera",
        "started_days_ago": 30,
        "due_in_days": 120,
        "milestones": ["Auth complete", "Billing live", "Public launch"],
        "repo": ("GITHUB", "https://github.com/acme-demo/customer-portal", "main"),
        "team": [("emp.patel", 60), ("emp.novak", 80)],
        "tasks": [
            {
                "title": "Email + password login flow",
                "description": "Session auth, lockout after repeated failures.",
                "status": TaskStatus.IN_PROGRESS,
                "priority": Priority.HIGH,
                "hours": 16,
                "assignee": "emp.patel",
                "due_in": 10,
                "branch": "feat/login-flow",
                # Progress is counted from these, not from the number above.
                "subtasks": [
                    {
                        "title": "Custom user model with email as the username field",
                        "guidance": (
                            "Set AUTH_USER_MODEL before the first migration - changing it "
                            "later is a rebuild. Lowercase the whole address on save, not "
                            "just the domain."
                        ),
                        "completion": (
                            "Added accounts.User on a UUID PK with USERNAME_FIELD='email'. "
                            "UserManager lowercases the full address so Alice@x.com and "
                            "alice@x.com cannot both exist. Verified with a case-clash test."
                        ),
                        "done": True,
                    },
                    {
                        "title": "Login view and form",
                        "guidance": (
                            "Email + password. Do not reveal whether an address has an "
                            "account - keep the failure message identical either way."
                        ),
                        "completion": (
                            "EmailLoginForm authenticates by email. The 'verify your inbox' "
                            "hint only appears once the password is correct, so the endpoint "
                            "cannot be used to enumerate accounts."
                        ),
                        "done": True,
                    },
                    {
                        "title": "Lockout after 5 failed attempts in 15 minutes",
                        "guidance": (
                            "Count per email AND per IP - either alone is trivially "
                            "sidestepped. Redis counters, not the database."
                        ),
                        "done": False,
                    },
                    {
                        "title": "Session cookie hardening",
                        "guidance": "HttpOnly, SameSite=Lax, Secure in production only.",
                        "done": False,
                    },
                ],
            },
            {
                "title": "Password reset by email",
                "status": TaskStatus.IN_REVIEW,
                "priority": Priority.MEDIUM,
                "hours": 8,
                "progress": 100,
                "assignee": "emp.patel",
                "due_in": 5,
            },
            {
                "title": "Billing history table",
                "status": TaskStatus.IN_PROGRESS,
                "priority": Priority.MEDIUM,
                "hours": 12,
                "assignee": "emp.novak",
                "due_in": 20,
                "branch": "feat/billing-history",
                "subtasks": [
                    {
                        "title": "Paginated table component",
                        "guidance": "Server-rendered with HTMX. No client-side sorting.",
                        "completion": (
                            "Partial at templates/partials/_table.html, swapped by HTMX on "
                            "page change. Sorting is a querystring param handled in the view."
                        ),
                        "done": True,
                    },
                    {
                        "title": "Invoice PDF download link",
                        "guidance": "Serve through a permission-checked view, never MEDIA_URL.",
                        "done": False,
                    },
                    {
                        "title": "Empty state for new customers",
                        "guidance": (
                            "A blank table reads as broken. Say why it is empty and what "
                            "will fill it."
                        ),
                        "done": False,
                    },
                ],
            },
            {
                "title": "Waiting on the payments API contract",
                "status": TaskStatus.BLOCKED,
                "priority": Priority.HIGH,
                "hours": 6,
                "assignee": "emp.novak",
                "due_in": 25,
                "waiting": (
                    BlockReason.DEPENDENCY,
                    "Payments team has not published the refund endpoint contract yet.",
                ),
            },
            {
                "title": "Support ticket submission",
                "status": TaskStatus.TODO,
                "priority": Priority.LOW,
                "hours": 10,
                "due_in": 40,
            },
            {
                "title": "Project scaffolding",
                "status": TaskStatus.DONE,
                "priority": Priority.MEDIUM,
                "hours": 4,
                "progress": 100,
                "assignee": "emp.patel",
                "due_in": -20,
            },
        ],
    },
    {
        "code": f"{DEMO_PROJECT_PREFIX}-002",
        "name": "Internal Metrics Dashboard",
        "description": "Operational dashboard for the delivery team.",
        "status": ProjectStatus.ACTIVE,
        "owner": "manager.chen",
        "started_days_ago": 10,
        "due_in_days": 60,
        "milestones": ["Data pipeline", "First charts"],
        "repo": ("GITLAB", "https://gitlab.com/acme-demo/metrics-dashboard", "develop"),
        "team": [("emp.haddad", 100), ("emp.olsen", 50), ("emp.tanaka", 40)],
        "tasks": [
            {
                "title": "Nightly aggregation job",
                "status": TaskStatus.IN_PROGRESS,
                "priority": Priority.URGENT,
                "hours": 20,
                "assignee": "emp.haddad",
                "due_in": 7,
                "branch": "feat/nightly-rollup",
                "subtasks": [
                    {
                        "title": "Celery beat schedule entry",
                        "guidance": "Tasks take IDs, not model instances. Must be idempotent.",
                        "completion": (
                            "Registered in CELERY_BEAT_SCHEDULE at 02:00 UTC. The task takes "
                            "a date string and upserts, so a retry recomputes rather than "
                            "double-counting."
                        ),
                        "done": True,
                    },
                    {
                        "title": "Aggregation query",
                        "guidance": "Watch the N+1. Check it with django-debug-toolbar.",
                        "done": False,
                    },
                    {
                        "title": "Backfill command for historic data",
                        "guidance": "Range of dates, resumable, safe to rerun.",
                        "done": False,
                    },
                    {
                        "title": "Alert when the job has not run in 36 hours",
                        "guidance": "A silent scheduler is worse than a loud failure.",
                        "done": False,
                    },
                ],
            },
            {
                "title": "Dashboard layout and empty states",
                "status": TaskStatus.IN_PROGRESS,
                "priority": Priority.MEDIUM,
                "hours": 14,
                "progress": 60,
                "assignee": "emp.olsen",
                "due_in": 15,
            },
            {
                "title": "Deploy pipeline for the reporting worker",
                "status": TaskStatus.TODO,
                "priority": Priority.HIGH,
                "hours": 8,
                "assignee": "emp.tanaka",
                "due_in": 21,
            },
            {
                "title": "Chart colour palette review",
                "status": TaskStatus.TODO,
                "priority": Priority.LOW,
                "due_in": 30,
            },
        ],
    },
]


class Command(BaseCommand):
    help = "Create demo users for local development."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset",
            action="store_true",
            help=f"Delete all @{DEMO_DOMAIN} users and demo projects before seeding.",
        )
        parser.add_argument(
            "--users-only",
            action="store_true",
            help="Skip projects and tasks.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            # These accounts share one published password. Creating them on a
            # non-DEBUG deployment would be handing out logins.
            raise CommandError("seed_demo refuses to run with DEBUG=False.")

        if options["reset"]:
            # Projects first: they PROTECT their owner, so deleting users would
            # fail while any demo project still points at one.
            projects = Project.all_objects.filter(code__startswith=DEMO_PROJECT_PREFIX)
            Task.all_objects.filter(project__in=projects).hard_delete()
            projects.hard_delete()
            deleted, _ = User.objects.filter(email__endswith=f"@{DEMO_DOMAIN}").delete()
            self.stdout.write(f"Deleted {deleted} demo record(s).")

        created_count = 0
        users = {}

        for handle, full_name, role, job_title, _manager in PEOPLE:
            email = f"{handle}@{DEMO_DOMAIN}"
            user = User.objects.filter(email=email).first()

            if user is None:
                user = User.objects.create_user(
                    email=email,
                    password=DEMO_PASSWORD,
                    full_name=full_name,
                    role=role,
                )
                created_count += 1

            # Demo accounts skip the mailbox round-trip; they are usable at once.
            user.role = role
            user.full_name = full_name
            user.is_active = True
            user.email_verified_at = user.email_verified_at or now()
            user.is_staff = role == Role.ADMIN
            user.is_superuser = role == Role.ADMIN
            user.save()

            Profile.objects.update_or_create(user=user, defaults={"job_title": job_title})
            users[handle] = user

        # Reporting lines, in a second pass so every manager already exists.
        for handle, _name, _role, _title, manager_handle in PEOPLE:
            if manager_handle:
                users[handle].manager = users[manager_handle]
                users[handle].save(update_fields=["manager"])

        summary = [f"\nSeeded {len(PEOPLE)} demo users ({created_count} new)."]

        if not options["users_only"]:
            projects, tasks, subtasks = self._seed_work(users)
            summary.append(
                f"Seeded {projects} project(s), {tasks} task(s), {subtasks} subtask(s), "
                "and 2 linked repositories."
            )

        summary += [
            f"\n  Password for all: {DEMO_PASSWORD}",
            f"  Admin:     admin@{DEMO_DOMAIN}",
            f"  Director:  director.mwangi@{DEMO_DOMAIN}  (both managers report to them)",
            f"  Managers:  manager.rivera@{DEMO_DOMAIN}, manager.chen@{DEMO_DOMAIN}",
            f"  Employees: emp.patel, emp.novak, emp.silva, "
            f"emp.haddad, emp.olsen, emp.tanaka (@{DEMO_DOMAIN})",
            # ASCII only: this prints to a Windows console, where cp1252 turns
            # typographic dashes into replacement characters.
            "\n  emp.silva is deliberately on no project. Sign in as them to see the",
            "  zero-default-access empty state exactly as a new hire would.",
        ]

        self.stdout.write(self.style.SUCCESS("\n".join(summary)))

    def _seed_work(self, users):
        """Two projects with real teams and a populated task board."""
        today = datetime.date.today()
        project_count = task_count = subtask_count = 0

        for spec in PROJECTS:
            owner = users[spec["owner"]]
            project, _created = Project.objects.update_or_create(
                code=spec["code"],
                defaults={
                    "name": spec["name"],
                    "description_md": spec["description"],
                    "status": spec["status"],
                    "owner": owner,
                    "created_by": owner,
                    "start_date": today - datetime.timedelta(days=spec["started_days_ago"]),
                    "due_date": today + datetime.timedelta(days=spec["due_in_days"]),
                },
            )
            project_count += 1

            for order, name in enumerate(spec["milestones"], start=1):
                Milestone.objects.update_or_create(
                    project=project,
                    name=name,
                    defaults={
                        "order": order,
                        "due_date": today
                        + datetime.timedelta(days=spec["due_in_days"] // 2 * order),
                    },
                )

            if repo_spec := spec.get("repo"):
                provider, url, default_branch = repo_spec
                ProjectRepository.objects.update_or_create(
                    project=project,
                    url=url,
                    defaults={
                        "provider": provider,
                        "default_branch": default_branch,
                        "is_primary": True,
                        "created_by": owner,
                    },
                )

            for handle, allocation in spec["team"]:
                ProjectAssignment.objects.get_or_create(
                    project=project,
                    employee=users[handle],
                    unassigned_at=None,
                    defaults={"assigned_by": owner, "allocation_percent": allocation},
                )

            for spec_task in spec["tasks"]:
                task, _ = Task.objects.update_or_create(
                    project=project,
                    title=spec_task["title"],
                    defaults={
                        "description_md": spec_task.get("description", ""),
                        "status": spec_task["status"],
                        "priority": spec_task["priority"],
                        "estimated_hours": spec_task.get("hours"),
                        "progress_percent": spec_task.get("progress", 0),
                        "created_by": owner,
                        "branch_name": spec_task.get("branch", ""),
                        "due_date": today + datetime.timedelta(days=spec_task.get("due_in", 14)),
                    },
                )
                task_count += 1

                if handle := spec_task.get("assignee"):
                    TaskAssignment.objects.get_or_create(
                        task=task,
                        employee=users[handle],
                        unassigned_at=None,
                        defaults={"assigned_by": owner},
                    )

                assignee = users[spec_task["assignee"]] if spec_task.get("assignee") else owner

                if waiting := spec_task.get("waiting"):
                    reason, note = waiting
                    TaskBlock.objects.get_or_create(
                        task=task,
                        resolved_at=None,
                        defaults={"reason": reason, "note": note, "raised_by": assignee},
                    )

                for order, sub in enumerate(spec_task.get("subtasks", []), start=1):
                    done = sub.get("done", False)
                    Subtask.objects.update_or_create(
                        task=task,
                        title=sub["title"],
                        defaults={
                            "guidance_md": sub.get("guidance", ""),
                            "completion_md": sub.get("completion", ""),
                            "status": SubtaskStatus.DONE if done else SubtaskStatus.TODO,
                            "order": order,
                            "created_by": owner,
                            "completed_by": assignee if done else None,
                            "completed_at": now() if done else None,
                        },
                    )
                    subtask_count += 1

                # Progress is counted, never seeded: whatever the subtasks say.
                task.recalculate_progress()

        return project_count, task_count, subtask_count
