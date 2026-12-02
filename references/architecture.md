# Architecture — ProgressTrack

> Status: design document (pre-implementation). Revise as the code lands; do not let this drift.
> Last updated: 2026-07-31

---

## 1. What this system is

A server-rendered Django application for tracking what remote employees actually do on projects.

- **Managers** create projects, assign them to employees, break them into tasks and then into **subtasks** — each carrying a brief of what to do and tips for doing it — and review progress.
- **Employees** work their assigned subtasks. Ticking one off requires writing **what you did and how you did it**, with **screenshots** as evidence. Task progress is then *counted*, not claimed (§5.3.1).
- **Administrators / developers** manage users, roles, permissions, and system health.

Each project links to its **repository**, and each task names the **branch** its work happens on (§5.7).

Authentication is **email + password** (no usernames). For the prototype, email is delivered to the **terminal** via Django's console email backend, so registration, verification, and password-reset flows are fully exercisable without an SMTP server.

### Non-goals (prototype scope)

- No real-time *collaboration* (no WebSockets/Channels, no chat or co-editing). One-way live
  updates — notifications and task changes pushed to the browser — *are* in scope, over SSE (§5.5.1).
- No SSO/OAuth, no MFA (hooks left open — see §12).
- No multi-tenancy. One organization per deployment.
- No object storage (S3) — local `MEDIA_ROOT` only.

---

## 2. Technology decisions

| Concern | Choice | Why |
|---|---|---|
| Package/dep manager | **uv** (already initialized) | Fast, lockfile-backed, `uv run` replaces manual venv activation |
| Python | **3.13** (pinned in `.python-version`) | Highest version Django 5.2 LTS officially supports. See §2.1 |
| Framework | **Django 5.2 LTS** | Long support window, widest third-party package compatibility. See §2.1 |
| Database | **SQLite** (WAL mode) | Prototype scope; schema stays Postgres-portable (see §5.6) |
| Broker + cache | **Redis 7**, native systemd service | Celery broker, Celery result backend, Django cache, rate-limit counters. See §3.1 |
| Async work | **Celery 5** + **celery-beat** | Thumbnails, email, digests, overdue sweeps |
| Email (prototype) | `django.core.mail.backends.console.EmailBackend` | "Terminal-based backend" — prints the full message to stdout |
| Templating | Django templates + **HTMX** + **Alpine.js** | Server-rendered; partial updates without an SPA |
| CSS | **Hand-written `static/css/app.css`** (design tokens + components) | See §2.2 — no build step at all. Tailwind was planned and dropped 2026-11-20 |
| Markdown editing | **EasyMDE** (vendored JS/CSS) | Client-side editor with preview; plain `<textarea>` fallback |
| Markdown rendering | **markdown-it-py** + **nh3** sanitizer, server-side | Never trust client-rendered HTML |
| Images | **Pillow** | Thumbnails, EXIF strip, dimension validation |
| Config | **django-environ** + `.env` | Split settings, no secrets in code |
| Tests | **pytest-django**, **factory-boy** | |
| Lint/format | **ruff** | |

### 2.1 Django version — decided

**Django 5.2 LTS on Python 3.13.** ✅

`uv init` originally pinned Python 3.14, but Django 5.2 LTS supports 3.10–3.13 only. The pin has been moved down: `.python-version` is `3.13` and `pyproject.toml` declares `requires-python = ">=3.13,<3.14"`. The upper bound is deliberate — it stops `uv` from silently resolving onto 3.14 and breaking Django.

Why LTS over the newer 6.0 line: extended security support, and every third-party package in §2 (Celery, Pillow, django-environ, pytest-django, factory-boy) has had time to settle against it. For an application whose value is a durable audit trail, boring beats current.

Consequence for later: moving to Django 6.x is a normal upgrade, but do it deliberately — read the 6.0 release notes for removals, and only then raise the Python ceiling.

### 2.2 "Modern UI, no Node server" — how

Requirement: a modern UI library with **no Node.js runtime**. The stack:

- **A hand-written stylesheet**, `static/css/app.css` — *decided 2026-11-20, replacing the planned Tailwind standalone CLI.* The theme already existed as CSS custom properties (three tones, light + soft dark, neumorphic shadows, a light edge), and the app needs a few dozen components, not a utility framework. No build step means nothing to run beside the server and nothing to forget before a commit. A small fixed set of utility classes (`.mb-2`, `.row`, …) replaces `style=""` attributes so the CSP can stay `style-src 'self'`.
- **HTMX** (~14 kB) — `hx-get` / `hx-post` / `hx-swap` attributes on ordinary Django templates. Views return HTML partials. This is what removes the need for a JS framework at all: task-list filtering, inline status changes, screenshot upload progress, and the update-review flow are all HTMX partial swaps.
- **Alpine.js** (~15 kB) — the small amount of purely-local state that HTMX shouldn't own: modals, dropdowns, image lightbox, drag-and-drop upload zone.
- **EasyMDE** — Markdown editor with a live preview pane and toolbar.

All three JS/CSS libraries are **vendored into `static/vendor/`**, not loaded from a CDN. Reasons: works offline, no third-party availability dependency, and it keeps the CSP tight (§10). Pin the versions in `references/vendor-versions.md` when you download them.

**Explicitly rejected:** `django-tailwind` (requires Node), DaisyUI / Flowbite / shadcn (npm-install plugins), any Vite/Webpack/esbuild pipeline, and — since 2026-11-20 — the Tailwind standalone CLI itself (a build step the design no longer needs). Bootstrap 5 via CDN was considered and rejected as less "modern" for this use.

---

## 3. Runtime topology

```
                 ┌─ Ubuntu 24.04 (WSL2) ────────────────────────────────────┐
                 │  ┌─────────────────────────┐                             │
 Browser ─ HTTP ─┼─▶│ Django (runserver/WSGI) │                             │
 (HTMX)          │  └────┬─────────────┬──────┘                             │
                 │   ORM │             │ enqueue / cache                    │
                 │       ▼             ▼                                    │
                 │  ┌──────────┐  ┌──────────────┐   systemd service        │
                 │  │ SQLite   │  │ Redis 7      │   127.0.0.1:6379 only    │
                 │  │ (WAL)    │  │ db 0 / 1 / 2 │   AOF on, noeviction     │
                 │  └──────────┘  └──┬────────▲──┘                          │
                 │      ▲   consume  │        │ schedule                    │
                 │  ORM │            ▼        │                             │
                 │      │  ┌──────────────┐  ┌─────────────┐                │
                 │      └──│ Celery worker│  │ Celery beat │                │
                 │         └───────┬──────┘  └─────────────┘                │
                 │                 └──▶ media/ (screenshots, thumbnails)    │
                 └──────────────────────────────────────────────────────────┘
```

Nothing is containerized. Redis is a system service; Django, the worker, and beat run under `uv run`.

Redis logical DBs: `0` = Celery broker, `1` = Celery results, `2` = Django cache/sessions/rate limits.

### 3.1 Dev environment (Ubuntu 24.04 on WSL2)

Real constraints, not hypotheticals:

- **The project moved from native Windows to WSL2 on 2026-11-18.** Originally Redis ran in Docker because it has no official Windows build, and the Celery worker needed `--pool=solo` because `prefork` does not work on Windows. Under Linux neither constraint exists, so Docker was dropped and the worker uses Celery's default pool.
- **Redis is the `redis-server` systemd service**, bound to `127.0.0.1:6379` only. Project settings live in `/etc/redis/redis.conf.d/epp.conf`: `appendonly yes` + `appendfsync everysec` so queued Celery tasks survive a restart, and `maxmemory 256mb` + `noeviction` so a full Redis errors rather than silently dropping a queued task. Setup commands are in the README.
- **Nothing is containerized.** Django, the Celery worker, and beat all run under `uv run` — the app reloads fast and the debugger attaches directly. Containerizing the app is a deployment concern, deferred to §12.
- **The repo must live on the Linux filesystem** (`~/projects/...`). Files under `/mnt/c` or `/mnt/d` cross the Windows boundary on every access — several times slower, and inotify-based reloaders miss changes.
- **SQLite + concurrent writers.** The web process and the Celery worker both write. Enable WAL and set a busy timeout (§5.6), and keep worker DB writes short.

---

## 4. Django project layout

```
ProgressTrack/
├── .claude/                     # ALL Claude Code state lives here (§13)
├── references/                  # architecture.md, todo.md, ADRs
├── config/                      # the Django "project" package
│   ├── settings/
│   │   ├── base.py
│   │   ├── dev.py               # console email, DEBUG, eager-celery toggle
│   │   ├── prod.py
│   │   └── test.py
│   ├── urls.py
│   ├── celery.py                # Celery app + autodiscovery
│   ├── wsgi.py
│   └── asgi.py
├── apps/
│   ├── core/                    # abstract models, mixins, permission policy, utils
│   ├── accounts/                # User, Role, Profile, auth flows
│   ├── projects/                # Project, ProjectAssignment, Milestone
│   ├── tasks/                   # Task, TaskAssignment, TaskUpdate, Screenshot
│   ├── reviews/                 # UpdateReview, review workflow
│   ├── notifications/           # Notification model + Celery email tasks
│   └── dashboard/               # role-specific landing pages, reports
├── templates/
│   ├── base.html
│   ├── partials/                # HTMX fragments (leading underscore convention)
│   └── <app>/...
├── static/
│   ├── css/app.css              # hand-written: tokens, components, utilities
│   ├── js/                      # theme.js, components.js (Alpine.data)
│   └── vendor/                  # htmx, alpine (CSP build); easymde in Phase 6
├── media/                       # uploads (gitignored)
├── tests/
├── manage.py
├── pyproject.toml
└── .env.example
```

Every app is a package under `apps/`, referenced as `apps.accounts` etc. Keep `INSTALLED_APPS` using the full dotted path so imports stay unambiguous.

---

## 5. Data model

### 5.1 accounts

**`User`** — custom, `AbstractBaseUser` + `PermissionsMixin`. Set `AUTH_USER_MODEL` **in the very first migration**; changing it later is a rebuild.

| Field | Notes |
|---|---|
| `id` | UUID primary key |
| `email` | `EmailField(unique=True)`, `USERNAME_FIELD`, normalized lowercase |
| `full_name` | |
| `role` | `CharField(choices=Role)` — denormalized fast path; Groups remain the source of permissions |
| `is_active` | False until email verified |
| `is_staff` / `is_superuser` | Django admin access |
| `email_verified_at` | nullable |
| `timezone` | employees are remote — store per-user tz, render local times |
| `manager` | `FK('self', null=True, related_name='reports')` — reporting line |
| `date_joined`, `last_login_ip` | |

`UserManager.create_user(email, password, **extra)` / `create_superuser`.

**`Role`** — `TextChoices`: `EMPLOYEE`, `MANAGER`, `ADMIN`.
`ADMIN` covers "administrator / developer".

**`EmailVerificationToken`** / **`PasswordResetToken`** — `token_hash` (never store the raw token), `expires_at`, `used_at`, `requested_ip`. Single-use.

**`Profile`** — avatar, job title, working hours, skills. One-to-one with User; separate so the auth table stays lean.

### 5.2 projects

**`Project`** — `code` (unique, human-readable e.g. `EPP-2026-014`), `name`, `description_md` + `description_html`, `status` (`DRAFT / ACTIVE / ON_HOLD / COMPLETED / ARCHIVED`), `owner` (FK User — the manager), `start_date`, `due_date`, `created_by`, timestamps.

**`ProjectAssignment`** — the join table that puts an employee on a project.
`project`, `employee`, `assigned_by`, `role_on_project` (`CONTRIBUTOR / LEAD / REVIEWER`), `allocation_percent` (1–100), `assigned_at`, `unassigned_at` (nullable — soft removal preserves history).
`UniqueConstraint(project, employee, condition=Q(unassigned_at__isnull=True))` so an employee cannot be double-assigned to a live project.

**`Milestone`** — optional grouping: `project`, `name`, `due_date`, `order`.

### 5.3 tasks

**`Task`** — `project`, `milestone` (null), `title`, `description_md`/`_html`, `status` (`TODO / IN_PROGRESS / BLOCKED / IN_REVIEW / DONE / CANCELLED`), `priority` (`LOW / MEDIUM / HIGH / URGENT`), `estimated_hours`, `due_date`, `created_by`, `branch_name` (§5.7), `progress_percent`, timestamps.

**`progress_percent` is computed, not claimed.** It is `done_subtasks / total_subtasks`, recalculated whenever a subtask changes — see §5.3.1. A self-reported percentage is the weakest possible progress signal ("90% done for 90% of the schedule"); counting finished units of work is objective and cannot be flattered. Only a task with *no* subtasks falls back to the value carried by its last manager-approved update.

**`TaskAssignment`** — `task`, `employee`, `assigned_by`, `assigned_at`, `unassigned_at`. Same soft-removal pattern as above.

### 5.3.1 Subtask — the unit of work

A task is a goal; a subtask is a thing someone actually does. This is where the manager's instructions and the employee's account of the work meet.

| Field | Notes |
|---|---|
| `task` | FK, `related_name='subtasks'` |
| `title` | |
| `guidance_md` / `_html` | **Manager's** brief: what to do, and tips for doing it |
| `completion_md` / `_html` | **Employee's** account: what I did, and how I did it |
| `status` | `TODO / IN_PROGRESS / BLOCKED / DONE` |
| `order` | position in the checklist |
| `created_by` | the manager who wrote it |
| `completed_by`, `completed_at` | who ticked it, and when |

Screenshots hang off the **subtask**, not off the periodic update — evidence belongs next to the specific piece of work it evidences, and asking for it twice is how you get it neither time.

**Ticking the box requires the explanation.** A subtask cannot reach `DONE` with an empty `completion_md`. This is the "claiming 100% requires a screenshot" rule applied one level down: a completion claim with no account of the work is a number, not evidence. The checkbox posts; when there is no explanation yet the server answers with the completion form rather than silently refusing.

**Who controls what.** The employee owns their subtasks — they may tick, untick and re-status freely, because a person must be able to correct themselves. The manager owns the parent **Task**'s status. That is the §7 division at a finer grain: an employee may say "I finished this piece", never "this task is Done".

### 5.3.2 TaskUpdate — the periodic narrative

With evidence living on subtasks, `TaskUpdate` becomes the *summary* layer: hours spent, blockers, and a written narrative over a period. It keeps its review workflow (§8) and its append-only guarantee, but it is no longer where an employee describes each individual piece of work. Duplicated writing is writing that stops happening.

**`TaskUpdate`** — the core artifact. This is what the employee writes.

| Field | Notes |
|---|---|
| `task`, `author` | FKs |
| `body_md` | raw Markdown as typed — the source of truth |
| `body_html` | sanitized render, generated on save, never user-supplied |
| `hours_spent` | Decimal |
| `progress_percent` | 0–100, what the employee claims |
| `blockers_md` | optional separate field — makes blockers queryable |
| `status` | `DRAFT / SUBMITTED / APPROVED / CHANGES_REQUESTED` |
| `work_date` | the day the work happened (≠ submission time) |
| `submitted_at`, `created_at`, `updated_at` | |

Updates are **append-only once submitted** — edits after submission create a new update rather than mutating history. That is the point of a progress log.

**`Screenshot`** — `update` (FK, `related_name='screenshots'`), `image` (`ImageField`, UUID filename), `thumbnail`, `caption`, `width`, `height`, `byte_size`, `content_type`, `checksum_sha256`, `uploaded_at`, `order`. Deduplicate per-update on checksum.

Upload path: `media/screenshots/<project_code>/<task_id>/<yyyy>/<mm>/<uuid>.<ext>`.

### 5.4 reviews

**`UpdateReview`** — `update` (OneToOne), `reviewer`, `decision` (`APPROVED / CHANGES_REQUESTED`), `comment_md`/`_html`, `reviewed_at`.
Only a manager on the parent project (or an admin) can create one. Approving an update is what moves `Task.progress_percent`.

### 5.5 notifications

**`Notification`** — `recipient`, `verb`, `actor`, generic target (`content_type` + `object_id`), `read_at`, `emailed_at`, `created_at`. In-app bell + email fan-out via Celery.

### 5.5.1 Live delivery — Server-Sent Events (decided 2026-11-20)

**Decision: push over SSE, not HTMX polling** — chosen as the lower *server* load at the sizing
target of ~10,000 concurrent users.

| at 10k online | Polling every 20 s | SSE |
|---|---|---|
| Requests/s with nothing happening | ~500 full requests (session, user, policy, response) | ~0 — idle connections |
| Steady CPU | ~1–2.5 cores answering "no change" | ≈0 idle; work only per real event |
| Memory | low | tens of KB per open connection (~hundreds of MB total, async) |
| Latency | up to the interval | ~instant |
| Auth | every poll | once, at connect |

Polling cost scales with *users × time*; SSE cost scales with *events*. In a progress tracker
events are rare relative to a poll interval, so SSE wins by orders of magnitude on requests.
WebSockets/Channels are not used: delivery is one-way, and bidirectional sockets would add a
channel layer for no gain. Revisit only if chat or presence is ever added.

How it must be built (Phase 8):

- **One async endpoint**, `GET /events/`, served by an ASGI server (uvicorn). An async view
  returning `StreamingHttpResponse` over an async generator. Everything else stays sync Django —
  a sync worker would be pinned for the whole life of each connection, which is the one thing
  that must not happen.
- **One Redis pub/sub subscription per process**, fanned out in memory to that process's
  connections — never one Redis connection per browser.
- **Write first, then publish.** A notification is a `Notification` row before it is an event,
  so delivery can change without touching the data, and a reconnecting browser catches up from
  `Last-Event-ID` against the table.
- **Auth and policy at connect.** The session authenticates the stream; each event is filtered
  through the same policy as the page it refers to. A heartbeat comment every ~25 s keeps
  proxies from idling the connection out.
- **Deployment**: nginx `proxy_buffering off` and a long `proxy_read_timeout` on `/events/`;
  HTTP/2, since HTTP/1.1 caps a browser at 6 connections per host (many tabs would stall).
- **Client**: HTMX's SSE extension, vendored like the rest (no Node). EventSource reconnects on
  its own; if SSE is blocked entirely, the bell falls back to a slow (60 s) poll.

**As built (Phase 8 step 4, 2026-12-02)** — `apps/notifications/live.py` (publish + per-process hub)
and `stream.py` (the stream), two deliberate departures from the plan above:

- **Not a Django view.** Django's ASGI handler runs each request in a thread-sensitive context:
  the first sync call (any classic middleware) gets the request its own OS thread until the
  response ends. As a view, 1,000 open streams held **1,001 threads**. `config/asgi.py` therefore
  routes `/events/` to a small ASGI app ahead of Django. Authentication is still Django's code
  (session store + `auth.get_user`, session-hash check included), run on the shared pool, which
  then gives its DB connection back. Host is checked against `ALLOWED_HOSTS`; GET only. A
  disconnect ends the stream immediately, not at the next heartbeat.
- **No HTMX SSE extension.** `static/js/live.js` (plain `EventSource`, ~150 lines) — events
  carry no HTML, only the recipient's own notification text/link/unread count, or a bare
  `queue` nudge that makes the queue page refetch through its normal view. Owning the client
  also gives the polling fallback (`/events/poll/`, 60 s) for free.

Streams are closed every `LIVE_MAX_STREAM_SECONDS` (30 min) and re-authenticated by EventSource
reconnecting, which is how a deactivated account loses its stream without a per-heartbeat
query. Under runserver (WSGI) `/events/` answers 204 and the page polls.

Measured on the dev machine (one uvicorn process, `DEBUG` off, idle streams held 30 s):

| | Django view (first cut) | ASGI app (shipped) |
|---|---|---|
| 2,000 streams: RSS per connection | ~360 KB | **~41 KB** |
| threads in the process | one per stream | **21, fixed** |
| 5,000 streams: RSS per connection | — | **~21 KB** (241 MB total) |
| idle CPU, 5,000 streams, 30 s | — | 2.2 s (one heartbeat round) |
| Redis connections for pub/sub | 1 | **1** |
| one publish → all streams | 2,000 in 69 ms | 5,000 in 215 ms |

### 5.6 Database notes

- **UUID PKs everywhere.** IDs appear in URLs (`/tasks/<uuid>/`); sequential integers leak volume and invite enumeration.
- **Markdown is stored twice** (`_md` source + `_html` render). Rendering on every page view is wasteful and makes the sanitizer a request-path dependency. Regenerate `_html` in a data migration if the sanitizer config changes.
- **Soft delete** via `deleted_at` on `Project`, `Task`, `TaskUpdate`. A default manager filters them out; an `all_objects` manager does not.
- **Portability:** avoid SQLite-only constructs. No `JSONField` querying tricks that break on Postgres, use `DecimalField` not `FloatField` for hours, always timezone-aware datetimes. Swapping to Postgres should be a settings change.
- SQLite pragmas at connect time: `journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON`.

---

### 5.7 Source control

A project points at where its code lives; a task names the branch its work happens on. This is link-building only — **no API calls, no tokens, no webhooks**. Adding OAuth to read a private repo would drag credential storage and rate limits into a prototype for the sake of a hyperlink.

**`ProjectRepository`** — `project`, `provider` (`GITHUB / GITLAB / BITBUCKET / OTHER`), `url`, `default_branch` (default `main`), `is_primary`, `created_by`.

**`Task.branch_name`** — optional, e.g. `feat/login-flow`.

Together they give the task page three links, built per provider:

| | GitHub | GitLab |
|---|---|---|
| Branch | `{url}/tree/{branch}` | `{url}/-/tree/{branch}` |
| Compare | `{url}/compare/{default}...{branch}` | `{url}/-/compare/{default}...{branch}` |
| Open PR/MR | `{url}/compare/{default}...{branch}?expand=1` | `{url}/-/merge_requests/new?…source_branch={branch}` |

**These URLs are attacker-influenced and end up in an `href`.** Three defenses:

1. `url` is validated `https://` only — `javascript:` and `data:` are rejected at the form, not just hidden by the template.
2. The host must match the chosen provider (`github.com` for `GITHUB`, and so on), so a repo link cannot quietly point somewhere else. `OTHER` accepts any https host and gets a plain link with no derived branch URLs.
3. Branch names are validated against git's own ref rules and URL-quoted, so a branch cannot break out of the path it is interpolated into.

Every rendered link carries `rel="noopener noreferrer"` and `target="_blank"`.

## 6. Roles and permissions

Three layers, all of which must agree. Do not collapse them.

### Layer 1 — Django Groups (role → permission set)

One Group per role, populated by an idempotent `sync_roles` management command (rerun after every migration; also called from a data migration so fresh clones are correct).

### Layer 2 — Custom model permissions

Declared in each model's `Meta.permissions`, beyond the default add/change/delete/view:

**projects.Project**
- `assign_project` — put an employee on a project
- `unassign_project`
- `view_all_projects` — see projects you do not own or belong to
- `archive_project`
- `change_project_status`
- `transfer_project` — hand a project to a different owner (director, admin)

**tasks.Task**
- `assign_task`
- `reassign_task`
- `view_team_tasks` — see tasks of your direct reports
- `view_all_tasks`
- `reopen_task` — pull a DONE task back

**tasks.TaskUpdate**
- `review_update` — approve / request changes
- `view_all_updates`
- `export_updates`

**accounts.User**
- `manage_roles` — change someone's role
- `deactivate_user`
- `view_audit_log`
- `impersonate_user` — admin/developer only, always audit-logged

### Layer 3 — Object-level policy

Model permissions answer "can this role ever do X". They cannot answer "can *this* manager assign *this* project". That lives in `apps/core/policy.py` as plain, unit-testable functions:

```python
def can_assign_project(user, project) -> bool: ...
def can_assign_task(user, task, employee) -> bool: ...
def can_review_update(user, update) -> bool: ...
def can_view_update(user, update) -> bool: ...
```

Enforced in three places, every time: the **view** (via a `PolicyRequiredMixin` / decorator that 403s), the **form/serializer** (queryset narrowing so the dropdown only ever contains legal choices), and the **template** (hide the button). Template-only hiding is not enforcement.

### Role capability matrix

Four roles since Phase 4c. "Line" means everyone below a director in the reporting chain, at any
depth (`User.reporting_chain_ids()`).

| Capability | Employee | Manager / Lead | Director / Senior mgr | Admin/Dev |
|---|:--:|:--:|:--:|:--:|
| Register / verify email / login | ✅ | ✅ | ✅ | ✅ |
| View projects they're assigned to | ✅ | ✅ | ✅ | ✅ |
| View other projects | ❌ | own + reports' | own + whole line's | ✅ all |
| Create project | ❌ | ✅ (owns it) | ✅ (for self or a line manager) | ✅ (any owner) |
| Hand a project to another owner | ❌ | ❌ | ✅ within line | ✅ |
| Assign employee to project | ❌ | ✅ own (checks §7) | ✅ line projects | ✅ |
| Put a manager on a project (lead) | ❌ | ❌ | ✅ line managers | ✅ anyone |
| Create / edit task | ❌ | ✅ own projects | ✅ line projects | ✅ |
| Assign task to employee | ❌ | ✅ (checks §7) | ✅ (checks §7) | ✅ |
| Follow team members' tasks | ❌ | direct reports | whole line | ✅ |
| Change own task status | ✅ | ✅ | ✅ | ✅ |
| Post task update + screenshots | ✅ | ✅ | ✅ | ✅ |
| Edit a **submitted** update | ❌ | ❌ | ❌ | ❌ (append-only) |
| Review / approve update | ❌ | ✅ own projects | ✅ line projects | ✅ |
| Review **own** update | ❌ | ❌ | ❌ | ❌ |
| Reopen a DONE task | ❌ | ✅ | ✅ | ✅ |
| Delete project / task (soft) | ❌ | ❌ (archive / cancel) | ✅ line | ✅ (+ restore) |
| Add people, set role & reporting line | ❌ | ❌ | ❌ | ✅ (People page) |
| Change **own** role / deactivate self | ❌ | ❌ | ❌ | ❌ |
| Deactivate (with hand-over) | ❌ | ❌ | ❌ | ✅ |
| View audit log | ❌ | ❌ | ❌ | ✅ |
| Django admin | ❌ | ❌ | ❌ | ✅ |

### 6.1 Registration and zero default access

**Decided:** registration is **open** — an employee signs up with their own email, verifies it from
the terminal-printed link, and logs in. No admin invite is required to get an account.

**But an account grants no visibility.** A newly registered employee sees **nothing** — no projects,
no tasks — until a manager assigns them. Assignment is the *only* thing that grants access to work.
There is no default project, no "public" project, no org-wide feed.

Mechanically:

- New users are created with `role = EMPLOYEE`, always. The role field is not settable from the
  registration form — a POST that includes `role=ADMIN` must be ignored, not honored. Only an admin
  with `manage_roles` can change it afterwards.
- `Project.objects.visible_to(employee)` returns only projects with a live `ProjectAssignment`
  for that user. On a fresh account that queryset is empty by construction, not by filtering.
- `Task.objects.visible_to(employee)` returns only tasks with a live `TaskAssignment`. Being on a
  project is necessary but **not** sufficient — an employee sees the project shell and its team, but
  only the tasks actually assigned to them. Assignment is per-task.
- Direct URL access to an unassigned project or task returns **403**, not 404-by-omission. The
  policy check runs before the object is loaded, so there is nothing to leak.

**The empty state matters.** A blank dashboard with no explanation reads as a broken app, and this
is every employee's literal first screen. It must say what is happening and what comes next —
"You're all set up. You'll see projects and tasks here once your manager assigns them." — with
their verified email shown so they can confirm the right account, and nothing else. No fake
placeholder cards, no sample data.

**Managers need to find these people.** The corollary requirement: a manager assigning a project
needs a directory of active, email-verified employees, with the unassigned ones surfaced — otherwise
new registrations sit invisible forever and the open-registration model quietly fails. The
assignment picker is that directory (queryset-narrowed per §7), and the manager dashboard carries an
"unassigned employees" count so new sign-ups are actionable rather than lost.

**What this buys:** onboarding costs an admin nothing, and access is still strictly earned. The
security property — *no assignment, no data* — holds regardless of how the account was created,
which is why open registration is safe here. An administrator can also **invite** someone from the
People page (an inactive account plus a 72-hour set-password link); the invitee starts exactly as
empty as a self-registered user.

### 6.2 Directors, and who provisions accounts (Phase 4c)

Decided from how comparable tools and access-control guidance handle it, not invented:

- **Only administrators create accounts and change roles.** Jira, Asana, and Monday.com all keep
  invitations and role changes at the org/site-admin tier; project and team managers add *existing*
  people to their own work. This is least privilege and separation of duties — a director arranges
  work, an administrator provisions identity. Directors and managers find people through the
  assignment picker, which lists only who they may actually add.
- **A director sees their whole reporting line, recursively.** The org-chart model (Oso's recursive
  `manager` relation; Microsoft Power Platform hierarchy security) rather than direct-reports-only
  (Zoho), because a director's direct reports are the managers — tracking the projects means seeing
  those managers' teams too.
- **A director has a manager's full powers over projects their line owns** (Microsoft's "full access
  to direct reports"), plus handing a project to another manager in the line, putting a line
  manager on a project as lead, and soft-deleting work. Never outside the line.
- Scope and permission stay separate checks, as Microsoft's model also insists: `roles.py` says what
  a director may *ever* do; `policy.oversees()` / `manages_project()` say *where*.

Kept for everyone, administrators included: nobody reviews their own update, and nobody changes
their own role or deactivates themselves (a compromised session cannot make itself permanent, and
the last admin cannot lock everyone out by accident).

Reporting lines are validated (`policy.can_report_to`): nobody reports to themselves, to an
employee, to someone junior, or to anyone below them — so the chain stays a tree.

### 6.3 Confirmation before consequential actions

Anything that **removes** access or work — delete, unassign, cancel or close, take off a task,
unlink a repository, change a role, deactivate, hand a project over — and anything that **grants**
access, i.e. assignment, goes through an "Are you sure?" page that says exactly what will happen
(`apps/core/confirm.py`). Creating a project or task does not ask: it grants nothing.

It is a server-rendered page, not a JavaScript `confirm()`, so it works before Phase 5 adds any JS.
The first POST renders it; its button re-POSTs the same fields plus `confirmed=1`, and the view
runs again from the top — every policy and form check is re-evaluated, so the flag grants nothing.
The policy check always runs *before* a confirmation can render: an unauthorized user gets 403.

### 6.4 When someone leaves — vacancies and hand-over

HR systems never leave a person reporting to an empty seat: Oracle and Workday-style processes move
direct reports to the leaver's own manager by default; Employment Hero refuses to finish offboarding
until reports are reassigned. Asana's own docs warn that deactivating a user does *not* move their
projects, which strands them — so hand over first, then deactivate. Here:

- **Deactivating** someone who has reports or owns projects **requires a successor in the same
  step**. It defaults to the leaver's own manager (skip-level); pick an interim cover if the role is
  vacant. Reports and projects move, each change audited. A successor promoted from the leaver's
  own direct reports takes their place in the line.
- **Hand over** on its own moves *chosen* reports and projects — this is how a vacancy is filled:
  the interim cover hands the inherited team to the permanent hire and keeps their own.
- Deactivation is soft and reversible. Assignments stay as history (`_active()` stops the person
  acting); outstanding email links are burned, and `deactivated_at` stops a later verification or
  reset link from reactivating the account.
- Open tasks the leaver held are **not** auto-reassigned — the confirmation page counts them, and
  their project's manager decides who takes each.
- The Django admin's bulk deactivate skips the hand-over, so the People page and the admin dashboard
  surface any **vacancy** — a live person reporting to an inactive one, or a project owned by one —
  with a link to hand it over.

Sources for §6.2–6.4 (researched 2026-11-18):
[Asana user roles](https://help.asana.com/s/article/understanding-user-role-permissions) ·
[Asana deprovisioning](https://help.asana.com/s/article/user-deprovisioning) ·
[monday.com account permissions](https://support.monday.com/hc/en-us/articles/360003457320-Account-permissions) ·
[Atlassian: inviting users](https://community.atlassian.com/forums/Jira-questions/Ability-to-Invite-Users/qaq-p/731936) ·
[Microsoft hierarchy security](https://learn.microsoft.com/power-platform/admin/hierarchy-security) ·
[Oso org-chart model](https://www.osohq.com/docs/modeling-in-polar/relationship-based-access-control-rebac/orgcharts) ·
[Zoho user hierarchy](https://help.zoho.com/portal/en/community/topic/user-hierarchy-in-zoho-projects) ·
[Oracle: direct reports on termination](https://docs.oracle.com/en/cloud/saas/human-resources/fawhr/what-happens-to-direct-reports-in-a-termination.html) ·
[Employment Hero offboarding](https://help.employmenthero.com/hc/en-gb/articles/360000976116-Offboard-and-terminate-an-employee)

---

## 7. Assignment checks (the "with checks" requirement)

Assignment is where a project-tracking tool usually goes wrong. Every check below is a function in `apps/core/policy.py` + a `clean()` on the form, and each gets its own test.

### Assigning an employee to a **project**

1. Actor holds `assign_project` **and** is the project owner, or is an admin.
2. Project status is `ACTIVE` or `DRAFT` — never `COMPLETED` / `ARCHIVED` / `ON_HOLD`.
3. Target user is `is_active` and `email_verified_at is not null`.
4. Target user's role is `EMPLOYEE` (managers are assigned as `LEAD`/`REVIEWER` only, and only by an admin).
5. Not already actively assigned (the partial unique constraint backstops this at the DB level).
6. **Allocation ceiling** — sum of `allocation_percent` across the employee's live project assignments + the new one ≤ 100. Over-allocation is a hard block for admins to override, a warning-with-confirm for managers.
7. Project `due_date`, if set, is in the future.

### Assigning a **task** to an employee

1. Actor holds `assign_task` and owns the parent project, or is an admin.
2. The employee is **actively assigned to the parent project** — no task assignment can bypass project membership. This is the invariant the whole permission model rests on.
3. Task status is not `DONE` / `CANCELLED`.
4. Task `due_date` ≤ project `due_date` (if both set).
5. **WIP limit** — employee has fewer than `MAX_ACTIVE_TASKS_PER_EMPLOYEE` (default 5, settings-tunable) tasks in `IN_PROGRESS`. Soft block: manager may override with a reason, recorded in the audit log.
6. Not already actively assigned to that task.
7. `estimated_hours` present when priority is `HIGH` or `URGENT`.

### Submitting a task **update**

1. Author is actively assigned to the task.
2. Task is not `CANCELLED`.
3. `body_md` is non-empty after stripping Markdown to text (blocks a submission of only whitespace or only an image).
4. `progress_percent` ≥ the last approved update's value — progress does not silently go backwards; regression requires an explicit `is_regression=True` + explanation.
5. Screenshot count ≤ `MAX_SCREENSHOTS_PER_UPDATE` (default 10).
6. Setting `progress_percent = 100` requires at least one screenshot. Evidence for a completion claim.
7. Rate limit: max N updates per task per hour (Redis counter).

### Reviewing an update

1. Reviewer holds `review_update` and owns the parent project, or is an admin.
2. Reviewer ≠ author. Nobody approves their own work, including managers.
3. Update status is `SUBMITTED`.
4. `CHANGES_REQUESTED` requires a non-empty `comment_md`.

---

## 8. Task update flow (end to end)

```
Employee opens task
  └─▶ "Post update" — EasyMDE Markdown editor + drag-drop screenshot zone
        │  (autosaves as DRAFT via HTMX every 30s)
        ▼
   Submit ──▶ validate §7 ──▶ status=SUBMITTED, submitted_at=now
        │
        ├─▶ markdown_it render ──▶ nh3 sanitize ──▶ body_html
        ├─▶ Celery: process_screenshot.delay(id)   # thumbnail, EXIF strip, checksum
        └─▶ Celery: notify_reviewers.delay(id)     # in-app + console email
        ▼
   Manager review queue (HTMX-filtered list)
        │
        ├─ Approve ──▶ UpdateReview(APPROVED)
        │               ├─▶ Task.progress_percent = update.progress_percent
        │               ├─▶ if 100 → Task.status = IN_REVIEW
        │               └─▶ Celery: notify author
        │
        └─ Request changes ──▶ UpdateReview(CHANGES_REQUESTED) + required comment
                                └─▶ Celery: notify author
                                    (employee posts a NEW update; the original stands)
```

### Markdown pipeline

`body_md` → `markdown-it-py` (CommonMark + tables, strikethrough, task lists; **no raw HTML**, `html=False`) → `nh3.clean()` with an explicit allowlist of tags/attributes → `body_html`.

Two independent defenses because Markdown-to-HTML is a classic XSS vector. `html=False` alone is not enough (link/image `href` schemes still need filtering — block `javascript:` and `data:`). Never render `body_md` client-side into the DOM; the EasyMDE preview pane uses its own isolated renderer and is preview-only.

### Screenshot pipeline

Upload → validate (`content_type` in allowlist, magic-byte sniff — **do not** trust the browser's `Content-Type`, ≤ 5 MB, ≤ 4096×4096, `Pillow.Image.verify()`) → store under a UUID filename (never the user's) → SHA-256 checksum for dedupe → Celery `process_screenshot`: strip EXIF (GPS in a remote worker's screenshot is a real privacy leak), generate a 400px thumbnail, backfill dimensions/size, mark `is_processed`.

Media is served by Django in dev. In production, put it behind a permission-checking view or an X-Accel/X-Sendfile handoff — `MEDIA_URL` served directly by the web server means **any** screenshot URL is public to anyone who guesses it, which defeats §6 entirely.

---

## 9. Celery tasks

| Task | Trigger | Purpose |
|---|---|---|
| `process_screenshot(id)` | on upload | thumbnail, EXIF strip, checksum, dimensions |
| `send_templated_email(...)` | various | console backend in dev; retries with backoff |
| `notify_reviewers(update_id)` | update submitted | notify project managers |
| `notify_author(review_id)` | review decided | notify the employee |
| `send_verification_email(user_id)` | registration | terminal-printed verification link |
| `render_markdown(model, pk, field)` | optional | offload heavy renders |
| `rebuild_project_stats(project_id)` | update approved | cache progress rollups in Redis |
| `sweep_overdue_tasks()` | **beat**, hourly | flag overdue, notify assignee + manager |
| `daily_digest()` | **beat**, 08:00 per-tz | manager summary of yesterday's updates |
| `stale_update_reminder()` | **beat**, daily | nudge employees with no update in N days |
| `purge_expired_tokens()` | **beat**, daily | delete used/expired auth tokens |
| `cleanup_orphan_media()` | **beat**, weekly | delete files with no DB row |

Conventions: tasks take **IDs, not model instances** (a pickled instance is stale by the time it runs); `acks_late=True` with `max_retries` + exponential backoff; idempotent so a retry is harmless; `CELERY_TASK_ALWAYS_EAGER=True` in `settings/test.py` so tests run inline.

---

## 10. Security

- **Passwords** — Argon2 (`argon2-cffi`) as the primary hasher, plus Django's validators; minimum length 12.
- **Email verification required** before login. `is_active=False` until verified.
- **Tokens** — stored as SHA-256 hashes, single-use, 24 h expiry (verification) / 1 h (password reset). Constant-time compare.
- **Rate limiting** — Redis-backed on login, registration, password reset, and update submission. Login lockout after 5 failures in 15 min, per email + per IP.
- **CSRF** on every mutating request, including HTMX (`hx-headers` with the token, set once on `<body>`).
- **CSP** — `default-src 'self'`; no CDN, no inline scripts (Alpine needs `unsafe-eval` unless you use its CSP build — use the **CSP build**).
- **XSS** — the §8 double-sanitize pipeline. Never `|safe` on anything but `body_html`.
- **IDOR** — every detail/update view filters the queryset by the policy, never `get_object_or_404(Task, pk=pk)` on its own. UUID PKs are defense-in-depth, not authorization.
- **Uploads** — magic-byte sniffing, size/dimension caps, UUID filenames, `X-Content-Type-Options: nosniff`, served through a permission-checked view.
- **Audit log** — append-only `AuditEvent` (actor, action, target, IP, user agent, metadata JSON) for: role changes, assignments/unassignments, review decisions, deactivations, impersonation, permission-denied events. Admin-readable only.
- **Secrets** — `.env`, never committed. `.env.example` holds keys with empty values.
- **Prod checklist** — `SECURE_HSTS_SECONDS`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_SSL_REDIRECT`, `X_FRAME_OPTIONS=DENY`, `DEBUG=False`, real `ALLOWED_HOSTS`. Gate with `manage.py check --deploy`.

---

## 11. Testing strategy

- **Policy functions** (`apps/core/policy.py`) — pure functions, exhaustively tested. Every rule in §7 gets a passing case and a failing case. This is the highest-value test surface in the app.
- **Permission matrix** — parametrized test walking every (role × view × object-ownership) combination asserting 200 / 403 / 302. Catches the regression where a new view forgets its mixin.
- **Model constraints** — the partial unique constraints and check constraints actually fire.
- **Markdown sanitizer** — an XSS corpus (`<script>`, `javascript:` href, `onerror` img, data-URI, nested HTML in code fences) asserting nothing dangerous survives.
- **Upload validation** — a `.png`-named file with EXE magic bytes is rejected; oversized image rejected; EXIF is actually stripped.
- **Celery** — eager mode, assert side effects; assert idempotency by running a task twice.
- **Views** — smoke tests per role using `factory-boy` fixtures.

Target: 100% coverage on `policy.py`, ≥80% overall.

---

## 12. Deliberate extension points

Left open, not built:

- `Notification` has an `emailed_at` — swap the console backend for SMTP/SES by changing one setting.
- The policy layer is framework-agnostic — a future DRF API reuses it verbatim.
- `User.timezone` exists from day one so digests can go out per-user-local without a migration.
- `Screenshot.checksum_sha256` makes an S3 migration a storage-backend swap.
- MFA: `User` has no `mfa_*` fields yet; adding a `TOTPDevice` model touches no existing table.
- **Containerization** — nothing is containerized today. A `docker-compose.yml` with `web`, `worker`, `beat`, Redis, and Postgres services plus a `Dockerfile` (`uv sync --frozen` + `uv run`) needs no application code changes. Deliberately deferred: containerizing the dev loop costs reload speed and debugger attachment for no prototype benefit.

---

## 13. Claude Code project state

Per the project instruction, **everything Claude Code produces or is configured with lives under `.claude/`**:

```
.claude/
├── CLAUDE.md              # project instructions (root CLAUDE.md is a one-line @import)
├── settings.json          # shared, committed: permissions, env
├── settings.local.json    # personal, gitignored
├── notes/                 # working notes, session summaries
├── artifacts/             # generated non-source output
├── skills/                # project-specific skills
└── commands/              # project-specific slash commands
```

The only exception is the root `CLAUDE.md`, which must exist at the repo root to be auto-loaded; it contains nothing but `@.claude/CLAUDE.md`.

`references/` is intentionally outside `.claude/` — these are project design documents for humans, not Claude Code state.

---

## 14. Open decisions

| # | Question | Resolution |
|---|---|---|
| 1 | ~~Django 6.0 + Py 3.14, or 5.2 LTS + Py 3.13?~~ | ✅ **Decided: Django 5.2 LTS + Python 3.13** — §2.1 |
| 2 | ~~Redis via Docker, WSL, or Memurai?~~ | ✅ **Decided: Docker**, then **superseded 2026-11-18: native Redis on WSL2** — §3.1 |
| 3 | ~~Self-registration open, or admin-invite only?~~ | ✅ **Decided: open registration, zero default access** — §6.1 |
| 4 | Should managers also be assignable as employees on tasks? | Open. Default **No** — keeps the review-separation rule in §7 clean |
| 5 | Time tracking: per-update `hours_spent` only, or timer? | Open. Default **per-update field only** |
