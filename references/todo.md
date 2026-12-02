# TODO — ProgressTrack

Build order. Each phase leaves the app runnable. Do not start a phase before its predecessor's
"Done when" holds. Companion doc: [architecture.md](architecture.md).

Last updated: 2026-11-18

Legend: `[ ]` todo · `[~]` in progress · `[x]` done · `[!]` blocked · **(D)** = decision needed first

---

## Phase 0 — Decisions & scaffolding

**(D)** Resolve these before writing code — they're in [architecture.md §14](architecture.md#14-open-decisions):

- [x] ~~Django 6.0 + Py 3.14 or 5.2 LTS + Py 3.13?~~ → **Django 5.2 LTS + Python 3.13.** `.python-version` repinned to `3.13`; `pyproject.toml` now declares `requires-python = ">=3.13,<3.14"` (the upper bound stops `uv` resolving onto 3.14 and breaking Django).
- [x] ~~Redis on Windows: Docker / WSL2 / Memurai.~~ → **Docker.** `docker-compose.yml` is written; Redis only, app stays on the host. *Superseded 2026-11-18: the project moved to WSL2, Redis is now a native systemd service and `docker-compose.yml` was deleted — see [architecture.md §3.1](architecture.md#31-dev-environment-ubuntu-2404-on-wsl2).*
- [x] ~~Open self-registration vs admin-invite?~~ → **Open registration, zero default access.** Anyone can sign up; they land as `EMPLOYEE` and see *nothing* until a manager assigns them a project and tasks. Full rules in [architecture.md §6.1](architecture.md#61-registration-and-zero-default-access).

Then:

- [x] `uv python install 3.13`; `uv run python -V` reports 3.13.11
- [x] `uv add "django>=5.2,<6.0" redis celery[redis] django-environ pillow markdown-it-py nh3 argon2-cffi` → Django 5.2.16
- [x] `uv add --dev pytest pytest-django pytest-cov factory-boy ruff django-debug-toolbar`
- [x] `uv run django-admin startproject config .`
- [x] Split settings: `config/settings/{base,dev,prod,test}.py`; `settings.py` deleted. `manage.py`→dev, `wsgi`/`asgi`→prod, pytest→test
- [x] `config/celery.py` + `config/__init__.py` exporting `celery_app` so `@shared_task` binds
- [x] `.env.example` + `.env` (gitignored, generated `DJANGO_SECRET_KEY`); `django-environ` wired
- [x] `apps/` package with `core`, `accounts`, `projects`, `tasks`, `reviews`, `notifications`, `dashboard` — each `AppConfig.name` is the full `apps.<x>` dotted path
- [x] `.gitignore` extended: `.env`, `media/`, `db.sqlite3*`, `bin/`, `.claude/settings.local.json`, `staticfiles/`, caches
- [x] `main.py` deleted (leftover from `uv init`)
- [x] `[tool.ruff]`, `[tool.pytest.ini_options]`, `[tool.coverage.*]` in `pyproject.toml`
- [x] SQLite pragmas on connect: WAL, `synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON` — [apps/core/apps.py](../apps/core/apps.py) via `connection_created`
- [x] Docker Desktop 29.6.2 confirmed; `docker compose up -d` → `epp-redis` healthy
- [x] `docker compose exec redis redis-cli ping` → `PONG`
- [x] `REDIS_URL` in `.env.example`; broker/results/cache derived as `/0`, `/1`, `/2` in `settings/base.py`
- [x] `README.md` written: prerequisites, setup, the four run commands, layout, Windows caveats
- [x] `tests/test_smoke.py` — 8 tests asserting the settings split, installed apps, eager Celery, and that both SQLite pragmas actually took effect

**Done when:** ✅ `manage.py check` clean under dev *and* test settings; `ruff check` clean;
`pytest` 8/8 green; `runserver` boots and serves `/admin/login/` with HTTP 200.

**Deliberately deferred to Phase 1:** `AUTH_USER_MODEL` is written into `settings/base.py` but left
**commented out**, because `apps.accounts.models.User` does not exist yet and Django's checks fail
on a dangling reference. Nothing has been migrated, so this is still safe — **do not run
`migrate` until it is uncommented**, or `contrib.auth` will create the default user table and the
swap becomes a rebuild.

---

## Phase 1 — Accounts: email auth + roles

- [x] `apps/core/models.py`: `TimeStampedModel`, `UUIDModel`, `SoftDeleteModel` + managers (`objects` hides deleted, `all_objects` does not; `QuerySet.delete()` overridden so `.filter().delete()` cannot hard-delete)
- [x] `accounts.User` — UUID PK, `email` as `USERNAME_FIELD`, `full_name`, `role`, `timezone`, `manager` self-FK, `email_verified_at`, `last_login_ip`
- [x] `UserManager.create_user` / `create_superuser` — `create_user` yields an **inactive, unverified** `EMPLOYEE`; `create_superuser` is usable immediately (nobody can click a link printed to their own console)
- [x] `AUTH_USER_MODEL` uncommented in `config/settings/base.py`
- [x] `accounts.0001_initial` generated **before** any other app migration, then `migrate`. WAL confirmed on the real db file.
- [x] `Role` TextChoices: `EMPLOYEE`, `MANAGER`, `ADMIN`
- [x] `Profile` (OneToOne): avatar, job title, bio, working hours, skills — auto-created by signal
- [x] `EmailVerificationToken`, `PasswordResetToken` — SHA-256 `token_hash` only, single-use, expiring; issuing a new one invalidates the outstanding one
- [x] Argon2 password hasher + validators (min length 12)
- [x] Registration view + form — **open to anyone**, email uniqueness case-insensitive
- [x] **`role` is forced to `EMPLOYEE` and is not a form field.** A plain `Form` (not a `ModelForm`) makes `role=ADMIN` in a POST body structurally impossible to honor. Tested, along with `is_staff`/`is_superuser` injection.
- [x] Login / logout views (email + password). Logout is **POST-only** — a GET logout can be fired by any `<img>` tag.
- [x] Email verification: send → click → activate → auto-login
- [x] Password reset request / confirm; a reset also verifies an unverified account (both prove mailbox control)
- [x] `EMAIL_BACKEND = console.EmailBackend` in dev — **the terminal-based backend for the prototype**
- [x] Email templates — **plain text only**, see the deviation note below
- [x] `manage.py sync_roles` (+ `--check`) — idempotent, reports permissions belonging to unbuilt phases. Groups are created by a **`post_migrate` receiver**, not a data migration; see the deviation note.
- [x] `manage.py seed_demo` — 1 admin, 2 managers, 6 employees with reporting lines. Refuses to run when `DEBUG=False` (the accounts share one published password). Projects/tasks/updates get added as Phases 3, 4, 6 land.
- [x] Django admin for `User` / `Profile` / both token models (tokens read-only — nothing to reveal and nothing worth hand-editing)
- [x] Signals: auto-create `Profile`; reconcile group membership on **every** save so a role change cannot leave stale privileges attached
- [x] Tests — 78 passing: registration, role injection, verification-required-to-login, expired/reused/forged tokens, resend, full reset flow, account-enumeration resistance, role→group mapping, `sync_roles` idempotency and drift repair

**Done when:** ✅ verified live against `runserver`, not just in tests — registered through the
HTTP endpoint, copied the verification link out of the terminal, followed it, landed signed-in on
the dashboard empty state, and confirmed the same link returns 400 on reuse.
`check` clean · `makemigrations --check` clean · `ruff` clean · `pytest` 78/78.

**Deviations from the plan, and why:**

1. **Email is plain text only, not txt + html.** The console backend dumps the entire MIME
   payload; a `multipart/alternative` message buries the verification link in quoted-printable
   HTML, which defeats the point of a terminal-based backend. Templates are also **ASCII-only** —
   an em-dash rendered as `?` in the Windows console during live testing.
2. **`sync_roles` is not called from a data migration.** `contrib.auth` creates `Permission` rows
   in its *own* `post_migrate` receiver, so a data migration runs before those rows exist and would
   assign nothing. Group creation is hooked to `post_migrate` in `apps/accounts/signals.py`
   instead, which fires after auth's receiver. Same guarantee — a fresh clone is correct with no
   extra step — by a mechanism that actually works.
3. **No "remember me" checkbox.** Session lifetime is left at the Django default; adding a
   long-lived session toggle before the lockout and rate-limiting work in Phase 10 would widen the
   window on a stolen session cookie for no prototype benefit.
4. **`apps/accounts/roles.py` names permissions for models that do not exist yet** (projects,
   tasks, reviews). `sync_roles` resolves what it can and reports the rest, so the file describes
   the finished permission model from the start. **Rerun `sync_roles` after Phases 3, 4, and 6** —
   `EMPLOYEE` and `MANAGER` currently hold 0 permissions because every one of theirs belongs to an
   unbuilt model.

---

## Phase 2 — Permission engine

This is the spine. Get it right before building views on top of it.

> **Ordering correction.** As written, this phase was unbuildable: `policy.py` answers questions
> about `Project`, `Task`, and `TaskUpdate`, none of which existed until Phases 3/4/6, so its gate
> (100% coverage) was unreachable. The intent was policy-before-**views**, not
> policy-before-**models**. The **model layer for projects, tasks, reviews, and screenshots was
> therefore pulled forward into Phase 2** — models, constraints, `Meta.permissions`, migrations, and
> admin only. Phases 3, 4, and 6 keep their forms, views, business-rule checks, and UI, and their
> model checkboxes are marked as landed here.

- [x] `Meta.permissions` on `Project`, `Task`, `TaskUpdate`, `User` — exactly the custom perms in [architecture.md §6](architecture.md#6-roles-and-permissions)
- [x] **Model layer pulled forward** (see note above): `Project`, `ProjectAssignment`, `Milestone`, `Task`, `TaskAssignment`, `TaskUpdate`, `Screenshot`, `UpdateReview` + partial unique constraints + migrations + admin
- [x] `apps/core/policy.py` — 26 predicates covering projects, tasks, updates, and users. Plain functions over `(user, object)`: no request, no queryset, no side effects.
- [x] `PolicyRequiredMixin` (CBV) + `@policy_required` (FBV) → 403 on failure, denial recorded to the audit log
- [x] Queryset narrowing: `Project.objects.visible_to(user)`, `Task.objects.visible_to(user)`, `TaskUpdate.objects.visible_to(user)`
- [x] **Zero default access** ([architecture.md §6.1](architecture.md#61-registration-and-zero-default-access)) — a fresh account's querysets are empty by construction, asserted for all three models plus anonymous
- [x] Project membership does **not** imply task visibility — asserted in both the policy and the queryset
- [x] Unassigned project/task access raises **403**, with the policy checked before the view body runs
- [x] `{% can %}` template tag + `|has_role` filter. An unknown policy name **raises** rather than returning False — a typo would otherwise hide a control forever, invisibly to review.
- [x] `AuditEvent` model + `record_audit()`. Append-only, admin read-only even for superusers, target stored denormalized so events survive deletion of what they describe, and a logging failure never rolls back the action being logged.
- [x] Permission denials audited via `deny()` in the enforcement helpers (a signal would not have seen the policy name or the target)
- [x] **100% coverage on `policy.py`** — verified, not asserted
- [x] Permission matrix test: every (role × actor-policy) pair asserted explicitly
- [x] **Layers-agree test** — `visible_to()` and the matching `can_view_*` policy must return the same set. Drift between them is the one bug neither layer's own tests would catch: a list showing rows whose detail page 403s.

**Done when:** ✅ `policy.py` at **100%** coverage (126/126 statements) · **231 tests** green ·
`ruff` clean · `check` clean · `makemigrations --check` clean.
`sync_roles` now resolves every permission: EMPLOYEE 5, MANAGER 24, ADMIN 36, zero missing.

**Two bugs this phase surfaced and fixed:**

1. **`post_migrate` sync only fired for `apps.accounts`**, which migrates first because everything
   else depends on it — so project/task/review permissions did not exist yet and none were
   assigned. Masked in dev by running `sync_roles` by hand; the test database had no such rescue,
   and 23 policy tests failed. The receiver now re-runs after **every** permission-owning app.
2. **`@policy_required` forwarded the `pk` kwarg alongside the fetched object**, forcing every view
   to accept a `pk` it does not need. The pk is now consumed — the view receives the object, so
   nothing is left to re-query with and bypass the narrowed manager.

---

## Phase 3 — Projects + assignment checks

> Models landed in Phase 2 (see the ordering note there). What remains here is forms, views, UI,
> and the quantitative assignment rules.

- [x] `Project` model (`code`, `status`, `owner`, dates, markdown description) — *Phase 2*
- [x] `ProjectAssignment` with `allocation_percent`, `role_on_project`, soft `unassigned_at` — *Phase 2*
- [x] Partial `UniqueConstraint(project, employee)` where `unassigned_at IS NULL` — *Phase 2*, race tested
- [x] `Milestone` model — *Phase 2*
- [x] Project CRUD views (manager/admin), list scoped by `visible_to`, with search + status filter
- [x] Project detail: overview, team (incl. past members), tasks, milestones, progress rollup
- [ ] **Assignment form implementing all 7 checks in [architecture.md §7](architecture.md#7-assignment-checks-the-with-checks-requirement)**
  - [x] actor owns project or is admin — `policy.can_assign_project`, *Phase 2*
  - [x] project status is `ACTIVE`/`DRAFT` — *Phase 2*
  - [x] target active + email-verified — *Phase 2*
  - [x] target role is `EMPLOYEE` (managers only by an admin) — *Phase 2*
  - [x] not already actively assigned — excluded from the dropdown; a lost race hits the DB constraint and becomes a message, not a 500
  - [x] allocation total ≤ 100% — blocked, with an override that **requires a reason** and writes its own `LIMIT_OVERRIDDEN` audit entry
  - [x] project due date in the future
- [x] Employee dropdown is queryset-narrowed — illegal choices never render. Doubles as the directory for finding new registrations (§6.1): active + verified employees only, **unassigned listed first**, with a capacity table beside the form.
- [x] Unassign (soft) with audit entry. POST-only, idempotent — a double submit does not double-audit.
- [x] Status changes are a separate action (`ProjectStatusForm`), not a field on the edit form
- [x] Milestones: create, name uniqueness per project, cannot outlast the project
- [x] Custom **403 page** + `handler403`, wired to `apps.core.views.permission_denied`
- [x] Tests — 53 in `tests/test_projects.py`: every §7 rule rejects, happy path assigns, lost race is a message, audit entries asserted, employee 403s and empty states verified

**Done when:** ✅ verified live against `runserver`, not only in tests:

```
employee 403 on unassigned project -> 403
manager assigns employee 60%       -> 302
employee can now open project      -> 200   (403 -> 200 on assignment alone)
over-allocation 60+60              -> "takes them to 120%"
override with reason               -> 302 + LIMIT_OVERRIDDEN {total_after: 120, reason: ...}
unassign                           -> 302 + PROJECT_UNASSIGNED
```

`ruff` clean · `check` clean · `makemigrations --check` clean · **284 tests in 7.3s** ·
`policy.py` still 100%.

**Two things this phase changed from the plan, and why:**

1. **`status` was dropped from `ProjectForm`.** It made the form require a value on create (a new
   project has no status yet), and more importantly it contradicted the separate status action —
   burying a state change inside a rename is how a project gets closed by accident. Status lives
   only in `ProjectStatusForm`, which warns when a project still has people on it.
2. **The "already assigned" check was removed from the form's `clean()`.** The field's queryset
   excludes current members and is re-evaluated on every submit, so `ModelChoiceField` rejects them
   first — the branch was unreachable code claiming to guard something. The real race is caught by
   the partial unique constraint and turned into a message by the view, which is now what the test
   asserts.

---

## Phase 4 — Tasks + task assignment checks

> Models landed in Phase 2 (see the ordering note there).

- [x] `Task` model (status, priority, `estimated_hours`, `due_date`, `progress_percent`) — *Phase 2*
- [x] `TaskAssignment` with soft unassign + partial unique constraint — *Phase 2*
- [x] Task CRUD (manager/admin). Status transitions live in `ALLOWED_TRANSITIONS` (`tasks/services.py`) rather than `clean()`, because they depend on *who* is asking — see the note below.
- [x] **Assignment form implementing all 7 task checks in §7**
  - [x] actor owns parent project or is admin — `policy.can_assign_task`, *Phase 2*
  - [x] **employee is actively assigned to the parent project** ← the core invariant. Lives in the policy layer, not the form, so nothing can route around it. *Phase 2*
  - [x] task not `DONE`/`CANCELLED` — *Phase 2*
  - [x] task due date ≤ project due date — `Task.clean()`, *Phase 2*
  - [x] WIP limit (`MAX_ACTIVE_TASKS_PER_EMPLOYEE`, default 5) — soft block; override **requires a reason** and writes its own `LIMIT_OVERRIDDEN` audit entry. Only `IN_PROGRESS` counts: a pile of TODOs is a backlog, not work in progress.
  - [x] not already actively assigned — excluded from the dropdown; a lost race hits the partial unique constraint and becomes a message
  - [x] `estimated_hours` required when priority is `HIGH`/`URGENT` — blocked at **assignment**, warned at creation (blocking creation would stop a manager drafting work before they have sized it)
- [x] Employee "My Tasks" view — grouped by status, filterable by text/status/priority, closed work hidden by default, with a WIP counter
- [x] Employee can change status on their own tasks. `DONE` and `CANCELLED` are **not rendered** for them, and posting either directly is rejected by `clean_status`.
- [x] Manager `reopen_task` — requires a reason, recorded in the audit log
- [x] `seed_demo` extended: 2 active projects, teams, 10 tasks across every status. `emp.silva` is deliberately on no project so the empty state is reachable without engineering it.
- [x] Tests — 55 in `tests/test_tasks.py`: every §7 task rule, transition matrix, reopen, view access

**Done when:** ✅ verified live, including a direct POST attempting to bypass the UI:

```
non-member in the assign dropdown        -> 0 occurrences (2 valid members listed)
force-assign non-member via POST         -> "Select a valid choice"; is_assigned_to = False
employee POSTs status=DONE               -> 200, task still "In review"
manager POSTs status=DONE                -> 302, task now "Done"
emp.silva (no project) my-tasks          -> explained empty state
```

`ruff` clean · `check` clean · `makemigrations --check` clean · **339 tests in 19.5s** ·
`policy.py` still 100%.

**One departure from the plan:** status transitions are **not** validated in `Task.clean()`.
`clean()` sees only the model, but "may this move to Done?" depends on who is asking — the same
transition is legal for a manager and illegal for the assignee. Putting it in `clean()` would
either need the model to know about the request user, or would have to permit `DONE` for everyone
and rely on the form alone. Instead `allowed_transitions_for(task, user)` is the single source, and
it is consulted **twice**: once to build the choices, once in `clean_status` to re-check on submit
(the task's state or the user's rights may have changed since the page rendered).

---

## Phase 4b — Subtasks & source control

Added after Phase 4, on request. Two changes that alter earlier decisions:

1. **Progress stops being self-reported.** `Task.progress_percent` becomes
   `done_subtasks / total_subtasks` ([architecture.md §5.3.1](architecture.md#531-subtask--the-unit-of-work)).
   Until now nothing wrote that field at all — the bars rendered seeded constants.
2. **Evidence moves down a level.** Screenshots and the "what I did" write-up attach to the
   **subtask**, not to the periodic `TaskUpdate`. Phase 6 shrinks accordingly: `TaskUpdate` keeps
   its review workflow and append-only guarantee but becomes the summary layer (hours, blockers,
   narrative). Asking for the same account twice is how you get it neither time.

- [x] `Subtask` model — `guidance_md` (manager's brief + tips), `completion_md` (employee's account), `status`, `order`, `completed_by`/`completed_at`
- [x] `Screenshot` re-parented: nullable FK to both `Subtask` and `TaskUpdate`, `CheckConstraint` that exactly one is set, plus `parent_task` to resolve either
- [x] **Ticking Done requires the explanation** — enforced in three places: `Subtask.clean()`, `SubtaskCompletionForm`, and `SubtaskStatusForm` (which would otherwise be a way around the form). The checkbox POST answers with the completion form rather than refusing silently.
- [x] Employee owns subtask status (tick, untick, re-status); manager owns the parent Task's status. Unticking keeps the write-up — it is still a true account of the work done.
- [x] `Task.recalculate_progress()` on a `post_save`/`post_delete` signal; falls back to the approved-update value when a task has no subtasks
- [x] `ProjectRepository` — provider, url, `default_branch`, `is_primary` (exactly one, enforced on save); `Task.branch_name`
- [x] Per-provider link building: branch / compare / open-PR for GitHub, GitLab, Bitbucket. **`OTHER` gets a plain link and no derived URLs** — we cannot know a self-hosted server's URL scheme, so we don't guess.
- [x] **URL safety**: https-only, host must match the chosen provider, git-ref validation + URL-quoting on branches, `rel="noopener noreferrer"` on every rendered link
- [x] Policy predicates: `can_view_subtask`, `can_manage_subtasks`, `can_work_subtask`, `can_manage_repositories` — `policy.py` still **100%** (138 statements)
- [x] Subtask checklist on the task detail page, completion form, repo/branch links on both task and project pages
- [x] `seed_demo`: 11 subtasks with real guidance and write-ups, 2 repos (GitHub + GitLab) with branches. **Progress is never seeded** — `recalculate_progress()` is called and whatever the subtasks say, stands.
- [x] Tests — 74 in `tests/test_subtasks.py`

**Done when:** ✅ verified live — a progress bar moved because a subtask was ticked, and for no
other reason:

```
starting progress            : 50%  (2/4 done)
tick an UNdocumented subtask : 50%  (2/4)  -> redirected to the write-up form
write up + tick              : 75%  (3/4)
untick a completed subtask   : 50%  (2/4)

task page repo links (rel=noopener on all 4):
  .../customer-portal
  .../customer-portal/tree/feat/login-flow
  .../customer-portal/compare/main...feat/login-flow
  .../customer-portal/compare/main...feat/login-flow?expand=1

POST javascript: repo URL    -> "must start with https://." , 0 rows stored
```

`ruff` clean · `check` clean · `makemigrations --check` clean · **413 tests in 9.4s**.

**Not built, deliberately:**

- **No GitHub integration.** No API calls, no OAuth, no tokens, no webhooks — confirmed by grep:
  `repos.py` imports only `re` and `urllib.parse`, for parsing and quoting strings. The manager
  types the URL and branch; the app stores them and builds hyperlinks by string concatenation.
- **No block on marking a Task `DONE` with subtasks outstanding.** Listed above as a warning, but
  a manager legitimately closes work with a subtask abandoned, and a warning nobody can act on is
  noise. Revisit in Phase 7, where completion is decided by approving an update.
- **Screenshot upload** — the model and constraints are ready, but Pillow validation, EXIF
  stripping and the permission-checked serving view stay in Phase 6.

---

## Phase 4c — Role hierarchy, people management, confirmations

Added after Phase 4b, on request. Design and the research behind it:
[architecture.md §6.2–6.4](architecture.md#62-directors-and-who-provisions-accounts-phase-4c).

- [x] `Role.DIRECTOR` ("Director / Senior manager"); MANAGER relabelled "Manager / Lead". `ROLE_RANK`, `OWNER_ROLES`
- [x] `User.reporting_chain_ids()` — recursive, cycle-safe; `deactivated_at` field
- [x] `roles.py`: DIRECTOR = MANAGER + `transfer_project`, `delete_project`, `delete_task`. No `accounts.*` — provisioning stays with ADMIN
- [x] Policy: `is_director`, `oversees`, `manages_project` covers a director's line; `can_set_project_owner`, `can_delete_project`, `can_delete_task`, `can_view_users`, `can_create_user`, `can_edit_user`, `can_report_to`; rule 4 lets a director put a line manager on a project — `policy.py` still **100%** (190 statements)
- [x] `visible_to()` director branches for projects, tasks, updates — layers-agree test extended to directors
- [x] Owner and assignee dropdowns narrowed to match the policy (`eligible_owners`, `assignable_employees(project, actor)`)
- [x] **People page** (admin): list/filter, invite (inactive account + 72h set-password link), edit name/title/role/reporting line, resend invite, deactivate, reactivate
- [x] **Offboarding hand-over**: successor required when the leaver has reports or projects, default = their own manager; **Hand over** moves chosen reports/projects (vacancy filled after interim cover); vacancy detection on People + admin dashboard
- [x] **Confirmation step** (`apps/core/confirm.py`) on delete, unassign, take-off, close/cancel, unlink repo, role change, deactivate/reactivate, hand-over, and assignment
- [x] Soft delete for projects (tasks go with it, one shared timestamp) and tasks; restore actions in the Django admin
- [x] 13 new audit actions (user created/updated, invite sent, reporting line, owner change, deleted/restored, …)
- [x] `seed_demo`: `director.mwangi@epp.local` over both managers
- [x] Tests — 99 new across `test_hierarchy.py`, `test_people.py`, `test_confirmations.py`; existing action tests now answer the confirmation

**Done when:** ✅ `ruff` clean · `check` clean · `makemigrations --check` clean · **529 tests** ·
`policy.py` 100% · verified against the dev database: the director sees both demo projects and all
10 tasks, gets the confirmation page on Delete (the owning manager gets 403), and deactivating Sam
Rivera proposes the director as successor for 3 reports and 1 project.

**Follow-ups, same phase (on request, 2026-11-20):**

- [x] Status labels: BLOCKED → **"Waiting on something"**, IN_REVIEW → **"Ready for review"** (labels only; stored values unchanged). A one-line meaning beside each choice on the status page.
- [x] Waiting requires a **reason** (requirement / dependency / access / decision / external / other) and a note. `TaskBlock` records each wait — opened on entry, closed on exit, duration kept; one open wait per task (partial unique constraint). `waiting_by_reason()` ready for the Phase 5 dashboard.
- [x] **Navigation**: Projects / My tasks removed from the nav. The home page *is* the project list (search, progress, open + waiting counts per project, counted over visible tasks only). `/projects/` redirects home. Project page lists its tasks first.
- [x] **Breadcrumbs** under the title: Projects › project › Tasks › task, on every project/task page.
- [x] **Theme**: real light/dark toggle (saved per browser, OS preference until chosen, no flash). Three-tone neumorphic palette — page / card / raised — soft dark rather than high-contrast. Styles moved out of `base.html` into `static/css/app.css`; script in `static/js/theme.js` (no inline code, CSP-ready). This is an interim stylesheet; Phase 5's Tailwind build replaces the file, not the design tokens.

**Not built, deliberately:**

- **Open tasks are not auto-reassigned on deactivation.** Who should take a piece of work is a
  per-task call for that project's manager; the confirmation page counts them instead.
- **No audit-log viewer yet** — still Phase 10. Every change above is recorded and visible in the
  Django admin meanwhile.
- **No in-app restore page.** Restore lives in the Django admin (staff only), which is enough for a
  prototype and keeps the destructive-and-reversible surface small.

---

## Phase 5 — UI shell (no Node)

See [architecture.md §2.2](architecture.md#22-modern-ui-no-node--how). Nothing here touches npm.

- [x] ~~Tailwind standalone CLI~~ → **hand-written `static/css/app.css`, no build step** (decided 2026-11-20; architecture.md §2.2). `static/src/` and `static/dist/` removed.
- [x] Vendor **HTMX 2.0.4** into `static/vendor/` — pinned, hashed in `references/vendor-versions.md`, no CDN
- [x] Vendor **Alpine.js 3.14.8 — the CSP build**; behaviour lives in `static/js/components.js` (`Alpine.data`), templates only name it
- [x] `base.html`: responsive shell, dark mode toggle, skip link, `hx-headers` CSRF token on `<body>`, `htmx-config` meta (no injected styles, no eval)
- [x] `templates/partials/` convention for HTMX fragments (leading underscore)
- [x] Component partials: toast (auto-dismiss, errors stay), modal (Esc / backdrop / focus return), empty state, pagination; buttons, cards, badges as CSS classes
- [x] Role-specific dashboards, below the project list on the home page (`apps/dashboard/services.py` — every figure narrowed by `visible_to()`, fixed query count regardless of team size, asserted):
  - [x] Employee — in progress / waiting / overdue / ready for review / updates sent back, each linking to the filtered board. *Recent updates and review feedback fill in when Phases 6–7 create them.*
  - [x] **Employee empty state** — "You're all set up. No projects yet." with their verified email; no placeholder cards, no sample data
  - [x] Manager — review-queue count (never their own updates), team workload (allocation, in progress vs WIP limit, waiting, overdue), project health in the list (progress, waiting, overdue)
  - [x] Director — the same across the whole line, plus **what work is waiting on**, counted by reason
  - [x] **"Employees on no project" list** — oldest sign-ups first, for managers, directors, and admins ([architecture.md §6.1](architecture.md#61-registration-and-zero-default-access))
  - [x] Admin — system health (Redis, task queue depth, database mode; never raises), recent audit activity, links to People and the Django admin. *Full audit-log viewer stays Phase 10.*
- [x] HTMX interactions — each a plain link/form without JS (`apps/core/htmx.py` picks full page vs fragment):
  - [x] Task board and home project list filter as you type (300 ms pause), swap only the list, keep the URL in step
  - [x] Inline status change: the task page's "Change status" loads the form into a dialog; its submit is an ordinary POST, so validation and the Done/Cancelled confirmation behave exactly as on the full page
  - [x] People list: 25 per page with "Load more", filters preserved
  - [ ] Live review queue → **Phase 7/8**: needs the review screen (7) and live delivery over SSE (8)
- [x] Accessibility pass: visible focus rings, skip link, dialog (role, label, Esc, backdrop, focus trap, focus returned), toasts in a polite live region (errors don't auto-dismiss), labelled search fields, native `<progress>` bars announced as "N% complete", breadcrumbs with `aria-current`, `prefers-reduced-motion`
- [x] **CSP-ready templates**: every `style=""` replaced by utility classes (progress bars became `<progress>`), no inline `<script>`/`<style>`, Alpine `x-data` names components only — all three asserted by tests so they cannot creep back

**Done when:** ✅ the app is usable and looks intentional, and `node`/`npm` appear nowhere in the
repo or run commands. 614 tests; every page renders for every role on the dev data with a fixed
query count (home 7–17, task page ≤ 18). Live review queue moves to Phases 7/8.

---

## Phase 6 — Task updates: Markdown + screenshots

The centerpiece feature.

> Models landed in Phase 2 (see the ordering note there). The Markdown pipeline, upload handling,
> editor, and submission checks are all still this phase's work.

- [x] `TaskUpdate` model — `body_md`, `body_html`, `hours_spent`, `progress_percent`, `blockers_md`, `status`, `work_date`, plus `is_regression`/`regression_reason` — *Phase 2*
- [x] `Screenshot` model — UUID filename via `screenshot_upload_path`, thumbnail, dimensions, `byte_size`, `checksum_sha256`, `order`, `is_processed`; partial unique constraint for per-update dedupe — *Phase 2*
- [x] Markdown pipeline: `markdown-it-py` (`html=False`, tables/strikethrough/tasklists) → `nh3` allowlist → every `*_html` field, rendered on save by `MarkdownFieldsMixin`; existing rows re-rendered by data migrations
- [x] Block `javascript:` and `data:` URI schemes in links and images (links https/http/mailto; images site-relative only)
- [x] Vendor **EasyMDE 2.18.0** (JS + CSS) into `static/vendor/` — no CDN fonts or dictionaries; plain `<textarea>` fallback when JS is off; loaded only on pages with a Markdown field
- [x] Editor: toolbar, live and side-by-side preview **rendered by the server sanitizer** (so preview = stored HTML), autosave-as-draft every 30 s while dirty (never submits), unsaved-changes warning. Fixed on the way: a POST from the "new update" page after autosave created the draft now writes into it instead of being redirected away
- [x] Drag-and-drop zone (Alpine `dropzone`) over a multi-file input; each file checked on its own, bad ones reported by name. *Deviation:* no client-side image preview (a `blob:` URL would need a CSP exception) and no drag-to-reorder — files keep upload order
- [x] Upload validation (`apps/tasks/screenshots.py`): size checked first, **magic-byte sniff** (browser `Content-Type` and extension ignored), `Pillow.verify()` + format must match the sniff, ≤5 MB, ≤4096×4096, decompression bombs refused
- [x] **EXIF/GPS stripped at upload** — re-encoded from pixels, orientation applied first (pulled forward from Phase 8; thumbnails stay in Phase 8)
- [x] Per-update (and per-subtask) dedupe on SHA-256 of the original bytes
- [x] Upload path `media/screenshots/<project_code>/<task_id>/<yyyy>/<mm>/<uuid>.<ext>` — the uploader's filename is never used
- [x] **Permission-checked serving view** (`tasks:screenshot`): visibility follows the parent update/subtask (draft screenshots private), `Cache-Control: private`, sandboxing CSP. The dev-only `static(MEDIA_URL)` route was removed, so dev behaves like production
- [x] **Submission checks (§7)** — run only on submit; drafts save freely (`apps/tasks/updates.py`, `UpdateForm`)
  - [x] author actively assigned to the task
  - [x] task not `CANCELLED` (also re-checked for a draft started before a cancellation)
  - [x] `body_md` non-empty after stripping to text (`plain_text`)
  - [x] `progress_percent` ≥ last approved (regression needs `is_regression` + explanation). On tasks with subtasks progress is counted, not asked
  - [x] ≤ `MAX_SCREENSHOTS_PER_UPDATE` (default 10) — at attach time and again at submit
  - [x] `progress_percent == 100` requires ≥1 screenshot
  - [x] Redis rate limit per task per hour (`MAX_UPDATES_PER_TASK_PER_HOUR`, default 4)
- [x] Submitted updates are append-only — no edit or discard path after `SUBMITTED`; submitting goes through the confirmation step
- [x] **Drafts are private to their author** — administrators included — in both `can_view_update` and `visible_to()`. One open draft per person per task (partial unique constraint); "Write an update" reopens it. Fixed: the task page listed `task.updates` unnarrowed
- [x] Update timeline on the task detail page: author, work date, submitted time, hours, progress delta, regression reason, blockers, rendered Markdown; update permalink page
- [x] Screenshot gallery + lightbox (Alpine `lightbox`; plain links without JS) on the timeline, the compose page, and the subtask write-up page; attach/remove (remove confirmed, drafts and workable subtasks only)
- [x] Tests: XSS corpus against the sanitizer; EXE-bytes-named-`.png` rejected; oversized rejected; each submission check

**Done when:** ✅ an employee can write a Markdown update with screenshots, and the XSS corpus test
passes clean. 737 tests; `policy.py` 100%. The JavaScript (editor, autosave, drop zone, lightbox) is
covered server-side only — no browser test harness yet (Phase 10).

---

## Phase 7 — Review workflow

- [x] `UpdateReview` model (OneToOne with update, decision, `comment_md`/`_html`) — *Phase 2*, with self-review and blank-rejection both blocked in `clean()`
- [x] Manager review queue (`reviews:queue`) — oldest first, filter by project / employee / age / text, HTMX-swapped rows, URL kept shareable. Filter choices come from the viewer's own queue
- [x] Review page: the update (rendered Markdown, screenshots, blockers) plus the last five updates on the task for context
- [x] Approve → `Task.recalculate_progress()` (rule 3b: adopts the approved figure only when the task has no subtasks); at 100 → `IN_REVIEW`, closing any open wait. Closed tasks stay closed
- [x] Request changes → **non-empty comment required** (form + model `clean()`)
- [x] **Reviewer ≠ author** in `can_review_update`; the queue excludes your own updates the same way. New `can_view_review_queue`
- [x] Both decisions go through the confirmation step, and a decision is final: the page 403s once decided, and `decide()` re-checks inside the transaction so two reviewers racing get one review and a "someone else reviewed this first" message
- [x] The review changes only the update's `status` — never its content (asserted)
- [x] Employee sees the comment on the task timeline and on **Sent back to you** (`reviews:sent_back`), linked from the dashboard; answering with a newer submitted update clears it from the count
- [x] Manager marks task `DONE` — the existing, confirmed status action; approval never does it
- [x] Tests — 31 in `test_reviews.py`: self-review, empty comment, progress propagation (with and without subtasks), double review and the race, scoping, filters, the full loop

**Done when:** ✅ a full loop runs: assign → work → update → review → changes → re-update → approve → done (`test_the_full_loop`). 768 tests; `policy.py` 100%. Live queue updates move to Phase 8 (SSE).

---

## Phase 8 — Redis + Celery

Redis can be wired earlier for caching; the worker lands here.

- [x] Native `redis-server` healthy (`redis-cli ping` → `PONG`); logical DBs 0=broker, 1=results, 2=cache
- [x] **Step 5** — `noeviction` and Redis outages handled: `apps/core/safecache.py` (`FailSoftCache`: failed read = miss, failed write = skipped, logged once a minute), `apps/core/sessions.py` (cached_db over it, so sign-in survives Redis being down; stock cached_db raises on create), `apps/core/queue.py` (`enqueue` runs a job inline when the broker refuses it; publish timeouts bounded). Checked for real against an unreachable Redis: sign-in 302 in 0.21 s
- [x] `config/celery.py` — app, autodiscovery, `acks_late` + `reject_on_worker_lost`, prefetch 1, time limits
- [x] `CELERY_TASK_ALWAYS_EAGER = True` in `settings/test.py`; `CELERY_EAGER=True` in `.env` runs jobs inline in dev
- [x] Django cache + sessions on Redis db 2
- [x] **Step 1** — `apps.core.tasks.send_email`: every account email (verification, reset, invitation) is rendered in the request and sent from the worker; retried with backoff on SMTP/connection errors; a redelivered job doesn't resend (cache-held digest, released on failure)
- [x] **Step 1** — `apps.tasks.tasks.process_screenshot`: 480px WebP thumbnail, queued `on_commit`, `is_processed`; galleries load `tasks:screenshot_thumb` (same policy, falls back to the original until ready), the lightbox opens the original. EXIF strip, checksum and dimensions stay in the upload request — a security step never waits on a queue
- [x] **Step 2** — `notify_reviewers` (the project owner; for an owner's own update, the first reviewer up their line — one person, not a broadcast), `notify_author` (approved / changes requested; the comment stays on the page), `notify_assignee`. Queued `on_commit`; each re-reads state and skips work that changed (already reviewed, unassigned)
- [ ] `rebuild_project_stats` → Phase 9 rollup
- [x] All tasks so far take **IDs or plain values, not model instances**, and are idempotent — each is run twice in `test_background.py`
- [x] **Step 3** — Celery Beat schedule (`CELERY_BEAT_SCHEDULE`): `sweep_overdue_tasks` (hourly; holders + owner, once per due date), `daily_digest` (runs hourly, emails managers and directors at `DIGEST_HOUR` in *their own* `User.timezone`, once per local day, nothing on a quiet day), `stale_update_reminder` (daily; in-progress work with no submitted update for `STALE_UPDATE_DAYS`, once per quiet spell), `purge_expired_tokens` (daily; used/expired > `TOKEN_RETENTION_DAYS`), `cleanup_orphan_media` (weekly; only `screenshots/` and `thumbnails/`, only files older than `ORPHAN_MEDIA_GRACE_HOURS`). `Notification.dedupe_key` makes repeating events notify once per occurrence
- [x] **Step 2** — `Notification` model (one row per person per event — unique constraint, so a rerun is a no-op; partial index for the unread count), bell + unread badge in the header, notifications page (paginated, mark all read), opening one is a POST that marks it read and redirects to a server-written local link, whose page runs its own policy. `policy.can_view_notification`: recipient only, admins included
- [x] **Step 4 — Live delivery over SSE** ([architecture.md §5.5.1](architecture.md#551-live-delivery--server-sent-events-decided-2026-11-20), "As built"): `/events/` is a small ASGI app routed ahead of Django (as a Django view every stream held its own thread — 1,001 threads for 1,000 streams), Django session auth at connect, one Redis pattern subscription per process, write-then-publish (`on_commit`), `Last-Event-ID` catch-up, 25 s heartbeat, streams re-authenticated every 30 min, immediate cleanup on disconnect, 60 s poll fallback (`/events/poll/`, and 204 under runserver). Bell badge, toast per notification, review queue refetches on `queue` events. No HTMX SSE extension — plain `EventSource` in `static/js/live.js`. **Load-tested**: 5,000 idle streams in one process at ~21 KB each, 21 threads, 1 Redis connection, one publish to all 5,000 in 215 ms
- [x] **Step 2** — Email fan-out: each new notification is emailed once (`emailed_at`) through `send_email`; links use `SITE_URL`
- [x] **Step 5** — One fixed-window counter (`apps/core/ratelimit.py`, fails open) behind sign-in lockout, update submissions, and the new limits: sign-ups per IP per hour (429), password-reset + verification emails per address and per IP per hour (same page either way, unknown addresses count too, so the limit leaks nothing)
- [x] Tests: eager-mode side effects; each job run twice to prove idempotency (`test_background`, `test_notifications`, `test_scheduled`), live delivery (`test_live`), outages and limits (`test_resilience`)

**Done when:** ✅ worker + beat run alongside the web server, submitting an update produces a thumbnail plus a terminal-printed notification email, the bell updates live — and losing Redis slows the site down instead of taking it offline.

---

## Phase 9 — Reporting & polish

- [x] **Step 1** — Project progress weighted by task estimates (`apps/projects/progress.py`): an unestimated task weighs as the average estimate, no estimates = plain mean, DONE = 100, CANCELLED left out. SQL for project lists (one query), Python for a loaded project; a randomized test holds them equal. The project page says how many tasks were estimated. **Not cached, on purpose**: progress is counted over the tasks the *viewer* may see, so one shared per-project figure would be wrong for employees, and the query is 5 ms for 200 projects × 50 tasks — invalidation risk for no gain. (`rebuild_project_stats` dropped with it.)
- [x] **Step 2** — `/reports/` (`apps/dashboard/reports.py`, `policy.can_view_reports`: managers, directors, admins). People = a manager's reports / a director's line / everyone for admins; rows = only what the viewer can open (`visible_to`), and the page says so
- [x] Productivity per person over 7 / 30 / 90 days — updates, hours logged, approved, sent back, approval rate (a dash, not 0%, when nothing was reviewed), awaiting review, last update; people with no updates still listed
- [x] Team workload — the dashboard's workload table, over the same people
- [x] Needs a look — overdue (days late, holders), waiting on something (reason, note, longest first), gone quiet (same rule as the reminder job). Lists capped at 50 with the total shown; fixed query count as the team grows (asserted)
- [x] **Step 3** — CSV export of updates (`policy.can_export_updates`; `apps/dashboard/exports.py`), from the reports page for 7 / 30 / 90 / 365 days. Exactly what the exporter can open, never drafts; Markdown exported as the plain words; review decision, reviewer and comment included. **Formula injection defused** (cells starting `= + - @` tab CR get a `'`). Streamed (`iterator`), UTF-8 with BOM for Excel, `no-store`, and audited (`UPDATES_EXPORTED`, with period and row count)
- [x] **Step 4** — Global search (`apps/dashboard/search.py`, `/search/`, box in the header): projects, tasks, updates, each from `visible_to(viewer)`; drafts never. Every word must match (AND across words, OR across fields), case-insensitive, `%`/`_` literal. Snippets come from the sanitized `*_html` via `as_text` (tags stripped, entities decoded, escaped exactly once — plain `striptags` double-escaped `&`). A test opens every result as the person who found it and expects 200
- [x] **Step 5** — Pagination where lists grow without bound: the home project list (paged *before* progress is computed) and the review queue (25 each; filters survive paging; the queue's filter choices now come from two `DISTINCT` queries instead of loading the whole queue). Already paged: People, notifications. Bounded by design: the task board (open work only), timelines (latest 20), report lists (50 + total)
- [x] N+1 sweep — every main page rendered as each demo role on the dev data, flagging any SQL shape repeated ≥ 3×: none found (2–21 queries a page). The fixed-count tests from Phases 5, 8 and 9 keep it that way
- [x] Indexes from `EXPLAIN QUERY PLAN` on the hot filters: `update_status_submitted` (review queue, no sort), `update_author_submitted` (a person's updates in a period), `notif_recipient_recent` (bell list, no sort), `task_due_status` (overdue — SQLite only prefers it once `ANALYZE` has statistics; Postgres uses it as is)
- [x] 403 (existing) / 404 / 500 pages. The 500 page stands alone — rendered with no request, so it queries nothing and doesn't extend `base.html`; a test crashes a view and checks no internals leak

**Done when:** ✅ a manager can see how their team is doing (weighted progress, reports, export) and find anything they can open, on pages whose query counts don't grow with the data. 965 tests; `policy.py` 100%.

---

## Phase 10 — Hardening & docs

- [ ] `manage.py check --deploy` clean under `settings/prod`
- [ ] CSP headers (`default-src 'self'`, no inline scripts); verify Alpine CSP build works under it
- [ ] Security headers: HSTS, `nosniff`, `X-Frame-Options: DENY`, secure cookies
- [x] Login lockout: 5 failures / 15 min, per email **and** per IP — *pulled forward, 2026-11-20* (`apps/accounts/throttle.py`). Refused before the password is checked; identical for unknown addresses; only wrong passwords count; success clears the email counter, never the IP one; audited with an email hash, not the address. Unlock: People page button or `manage.py unlock_login`.
- [ ] **Deploy note for the lockout**: it keys on `REMOTE_ADDR`. Behind nginx/a load balancer every request shares the proxy's IP — set `REMOTE_ADDR` from the proxy's `X-Forwarded-For` in a trusted-proxy middleware first, or the per-IP limit locks everyone out together.
- [ ] Audit-log viewer for admins (read-only, filterable)
- [ ] Structured logging; separate security log
- [ ] `≥80%` overall coverage, `100%` on `policy.py`
- [ ] Fixture-based smoke test walking the full lifecycle
- [ ] README: setup, run commands, WSL caveats, screenshots
- [ ] Update [architecture.md](architecture.md) to match what was actually built; log deviations as ADRs in `references/adr/`

---

## Backlog (explicitly not in the prototype)

- SMTP/SES email (swap one setting — [architecture.md §12](architecture.md#12-deliberate-extension-points))
- REST API (DRF) reusing `policy.py` unchanged
- WebSocket / Channels — only if two-way features (chat, presence) are ever wanted; one-way live updates use SSE (Phase 8)
- MFA / TOTP
- S3 media storage
- Postgres migration (schema is kept portable — [architecture.md §5.6](architecture.md#56-database-notes))
- Time-tracking timer, Gantt view, Slack/Teams notifications, PDF reports

---

## Standing rules

1. **Never mutate a submitted `TaskUpdate`.** Corrections are new updates. The log is the product.
2. **Three-layer permission checks, every time:** view (403) + form (queryset narrowing) + template (hide). Template-only hiding is not enforcement.
3. **Never `get_object_or_404(Model, pk=pk)` without a policy filter.** UUID PKs are not authorization.
4. **`|safe` is only ever applied to `body_html`**, which came out of the sanitizer.
5. **Celery tasks take IDs, are idempotent, and retry with backoff.**
6. **No Node.** If a UI dependency needs `npm install`, find another way.
7. **`.claude/` holds all Claude Code state** — settings, notes, artifacts, skills, commands. `references/` is for human design docs.
8. **Zero default access.** Assignment is the only thing that grants visibility. No default project, no public project, no org-wide feed. A new employee's dashboard is empty by construction.
9. **Django 5.2 LTS / Python 3.13.** `requires-python` is capped `<3.14` deliberately — do not raise it.
