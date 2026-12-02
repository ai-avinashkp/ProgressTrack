# ProgressTrack

![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-5.2_LTS-092E20?logo=django&logoColor=white)
![HTMX](https://img.shields.io/badge/HTMX-2.0-3366CC?logo=htmx&logoColor=white)
![Alpine.js](https://img.shields.io/badge/Alpine.js-3.14_(CSP_build)-8BC0D0?logo=alpinedotjs&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![Celery](https://img.shields.io/badge/Celery-5-37814A?logo=celery&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/tests-pytest-0A9EDC?logo=pytest&logoColor=white)
![Policy coverage](https://img.shields.io/badge/policy_coverage-100%25-brightgreen)
![Ruff](https://img.shields.io/badge/lint-ruff-D7FF64?logo=ruff&logoColor=black)
![No Node](https://img.shields.io/badge/Node.js-not_required-lightgrey?logo=nodedotjs&logoColor=white)

I built ProgressTrack to answer one question a manager of remote people keeps asking: *what has
actually been done?* Not "how is it going" — what was done, how, and with what evidence.

Managers create projects, put people on them, and break the work into tasks and subtasks. People
write up what they did in Markdown, attach screenshots, and the manager reviews it. Progress is
**counted** from finished subtasks rather than typed in as a percentage, and a submitted update can
never be edited — corrections are new updates. The log is append-only, because a progress record
you can rewrite isn't a record.

![A project page as an employee sees it: progress weighted by estimate, open, done, overdue and waiting counts, the tasks assigned to them, and the project team](docs/screenshots/project-page.png)

*A project as an employee sees it — only the tasks handed to them, with progress weighted by
estimate.*

![The notifications page with its empty state, shown with the Django debug toolbar open in development](docs/screenshots/notifications.png)

*Notifications, here empty — shown in development with the debug toolbar open.*

---

## What it does

- **Four roles** — Employee, Manager / Lead, Director / Senior manager, Administrator — with what
  each can see and do worked out from how tools like Jira, Asana, and Microsoft's hierarchy security
  handle it. A director sees everything down their reporting line; nobody approves their own work.
- **Zero default access.** Anyone can register, but a new account sees *nothing* until a manager
  assigns them. Being on a project doesn't even reveal its tasks — visibility is per task.
- **Assignment with checks.** Seven rules for putting someone on a project (capacity over 100%
  needs a written reason that goes in the audit log), seven more for tasks, including the one the
  whole model rests on: you can't hand someone a task on a project they're not part of.
- **"Waiting on something"** instead of a bare *Blocked* — with a required reason (missing
  requirement, dependency, access, decision, external party) so a manager can see *why* work is
  stuck across a team.
- **Offboarding that doesn't strand people.** Deactivating a manager requires naming a successor,
  defaulting to their own manager, so nobody reports to an empty seat and no project is left without
  an owner. Filling the vacancy later is a hand-over.
- **Reviews with a paper trail.** Managers work through a queue of submitted updates and either
  approve one, which moves the task's progress, or send it back with a comment that says what to
  change. Nobody reviews their own update, a decision is final, and the employee answers with a
  *new* update. Reaching 100% puts the task in "Ready for review", but marking it Done stays a
  separate decision for the manager.
- **Notifications that arrive live** — a bell, a toast, and a review queue that fills itself in,
  plus an email for each, a morning digest for managers in their own timezone, and a nudge when
  someone's work has gone quiet.
- **Reports a manager can act on**: progress weighted by task estimates, each person's updates,
  hours and approval rate, and what's overdue, waiting, or gone quiet — with a CSV export that
  can't smuggle a spreadsheet formula. Search across everything you're allowed to open.
- **"Are you sure?"** before anything that removes access or work — and before assignment, since
  that's what grants it.
- **Role dashboards**: team workload (allocation, work in progress against a limit, waiting,
  overdue), what work is waiting on, new sign-ups nobody has placed yet, and system health for
  admins.
- **Light and soft-dark themes**, a project-first layout with breadcrumbs, and live filtering —
  all of which still works with JavaScript turned off.

## How I built it

A few decisions I'd point at if you're reading the code:

- **Every authorization decision lives in one file**, [`apps/core/policy.py`](apps/core/policy.py),
  as plain `(user, object) -> bool` functions with 100% test coverage. It's checked in three places
  every time: the view (403), the form (illegal choices never render), and the template (the button
  is hidden). Hiding a button is never treated as enforcement.
- **List pages and detail pages can't disagree.** `Model.objects.visible_to(user)` narrows every
  list, and a test asserts it returns exactly what the matching policy allows — otherwise a list
  could show rows whose page returns 403.
- **Markdown is rendered once, on save, through an allowlist sanitizer**
  ([`apps/core/markdown.py`](apps/core/markdown.py): markdown-it-py with raw HTML off, then nh3). A
  corpus of 29 XSS payloads is checked by parsing the output the way a browser would, and a test
  fails if a template marks anything else as safe.
- **No Node, no build step, no inline code.** CSS is hand-written with design tokens; HTMX and the
  Alpine CSP build are vendored with pinned versions and hashes. Every template is free of `style=""`
  and inline `<script>` — tests enforce it — so the content security policy can be `'self'` only.
- **Security details I cared about**: sign-in lockout (5 failures in 15 minutes, per email *and* per
  IP, identical for addresses that don't exist), no open redirects, single-use hashed tokens,
  soft deletes that an admin can restore, and an append-only audit log.
- **Live updates use Server-Sent Events, not polling.** I worked out that at 10,000 concurrent users,
  polling every 20 seconds is ~500 requests a second of "nothing changed", while an idle SSE
  connection costs almost nothing. Then I measured it: the first version, a normal Django view,
  quietly held one thread per open tab (1,001 threads for 1,000 tabs), so the stream became a small
  ASGI app that still uses Django's own session check. One process now holds 5,000 idle streams at
  ~21 KB each, on 21 threads and a single Redis connection. Details and numbers in
  [architecture.md §5.5.1](references/architecture.md#551-live-delivery--server-sent-events-decided-2026-11-20).

The full design — data model, permission layers, every assignment rule — is in
[references/architecture.md](references/architecture.md), and the phase-by-phase build log, with what
I deliberately left out and why, is in [references/todo.md](references/todo.md).

## Status

| Phase | | |
|---|---|---|
| 0–1 | Scaffolding, email auth, roles | ✅ |
| 2 | Permission engine | ✅ |
| 3–4b | Projects, tasks, subtasks, assignment checks, repository links | ✅ |
| 4c | Director role, people management, offboarding, confirmations | ✅ |
| 5 | UI: dashboards, HTMX interactions, accessibility | ✅ |
| 6 | Task updates — Markdown editor, drafts, screenshots with checked uploads | ✅ |
| 7 | Review workflow — queue, approve or send back, feedback loop | ✅ |
| 8 | Background jobs, notifications, live updates (SSE), surviving Redis outages | ✅ |
| 9 | Weighted progress, reports, CSV export, search | ✅ |
| 10 | Hardening, production settings | ⏳ |

---

## Running it

I develop on Ubuntu 24.04 under WSL2. You'll need [uv](https://docs.astral.sh/uv/) (it installs
Python 3.13 itself) and Redis 7 as a system service:

```bash
sudo apt install -y redis-server
sudo mkdir -p /etc/redis/redis.conf.d
printf 'appendonly yes\nappendfsync everysec\nmaxmemory 256mb\nmaxmemory-policy noeviction\n' \
  | sudo tee /etc/redis/redis.conf.d/epp.conf
echo 'include /etc/redis/redis.conf.d/*.conf' | sudo tee -a /etc/redis/redis.conf
sudo systemctl restart redis-server
redis-cli config get maxmemory-policy        # -> noeviction
```

`appendonly` keeps queued jobs across a restart, and `noeviction` means Redis never quietly drops a
queued job to free memory. The default config only listens on localhost — keep it that way.

Then:

```bash
git clone https://github.com/ai-avinashkp/ProgressTrack.git && cd ProgressTrack
uv sync
cp .env.example .env    # set DJANGO_SECRET_KEY — generate one with:
uv run python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"

uv run python manage.py migrate
uv run python manage.py seed_demo      # demo organisation: admin, director, 2 managers, 6 employees
uv run python manage.py runserver      # http://127.0.0.1:8000
```

The demo accounts and their shared password are printed by `seed_demo` and listed in
[user.txt](user.txt). It refuses to run with `DEBUG=False`. All email — verification, password reset,
invitations — is printed to a terminal, so nothing needs an SMTP server.

Email and screenshot thumbnails are background jobs, so run a worker alongside the web server.
That's where the emails get printed:

```bash
uv run celery -A config worker -l info
uv run celery -A config beat -l info      # scheduled jobs: overdue alerts, digest, reminders, cleanup
```

To run without a worker, set `CELERY_EAGER=True` in `.env` and jobs run inline, printing to the
`runserver` terminal instead.

For live updates (the notification badge, toasts, and a review queue that fills in by itself),
serve the site with uvicorn instead of `runserver`:

```bash
DJANGO_SETTINGS_MODULE=config.settings.dev uv run uvicorn config.asgi:application --reload
```

Under `runserver` everything still works; the badge just refreshes every 60 seconds instead.

### Tests and checks

```bash
uv run pytest                              # full suite
uv run pytest --cov=apps.core.policy       # the 100% file
uv run ruff check . && uv run ruff format .
uv run python manage.py check
```

## Layout

```
config/       settings split into base / dev / prod / test, Celery app, URLs
apps/
  core/       policy.py, Markdown pipeline, confirmations, audit log, soft delete
  accounts/   users, roles, invitations, people management, sign-in lockout
  projects/   projects, teams, milestones, repository links
  tasks/      tasks, subtasks, waits, updates
  reviews/    review queue, decisions, "sent back to you"
  dashboard/  the home page and role dashboards
templates/    pages; partials/ holds the HTMX fragments
static/       css/app.css, js/, vendor/ (pinned HTMX + Alpine)
references/   architecture.md, todo.md, vendor-versions.md
tests/        pytest suite
```

## Notes

- **If Redis goes down, the site keeps working, more slowly.** Sessions fall back to the database,
  rate limits stop counting (and say so in the log), and background jobs run inside the request
  instead of on the worker. Live updates pause until it's back. `systemctl status redis-server`
  if the logs start saying "carrying on without it".
- On WSL, keep the repository on the Linux side (`~/...`), not under `/mnt/c`; it's several times
  faster and file watching works.
- SQLite runs in WAL mode with a busy timeout, because the web process and the worker both write.
  The schema is kept Postgres-portable for when it outgrows SQLite.
- Django 5.2 LTS doesn't support Python 3.14, so `requires-python` is capped below it on purpose.
