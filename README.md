# Employee Project Progress

Django application for tracking what remote employees actually do on projects.

Managers create projects, assign employees with validation, and break work into tasks. Employees
post **task updates** — a Markdown write-up of what they did, with **screenshots** as evidence.
Managers review and approve. Administrators manage users, roles, and permissions.

Authentication is **email + password**. In the prototype, all outgoing mail is printed to the
terminal by Django's console email backend, so registration, verification, and password reset work
without an SMTP server.

**Registration is open, but an account grants no visibility.** A new employee sees no projects and
no tasks until a manager assigns them. Assignment is the only thing that grants access.

- Design: [references/architecture.md](references/architecture.md)
- Build order: [references/todo.md](references/todo.md)

---

## Stack

uv · Python 3.13 · Django 5.2 LTS · SQLite (WAL) · Redis 7 (Docker) · Celery 5 + beat
Django templates + HTMX + Alpine.js + Tailwind (standalone CLI) · EasyMDE
`markdown-it-py` + `nh3` · Pillow · pytest-django · ruff

**No Node.** There is no `package.json`, no `node_modules`, and no build server. Tailwind runs from
a self-contained binary; HTMX, Alpine, and EasyMDE are vendored into `static/vendor/`.

---

## Prerequisites

- [uv](https://docs.astral.sh/uv/) — manages Python 3.13 and all dependencies
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) — runs Redis, which has no
  official Windows build

---

## Setup

```bash
git clone <repo> && cd App-EmployeeProjectProgress

uv sync                       # installs Python 3.13 + all dependencies

cp .env.example .env          # then set DJANGO_SECRET_KEY:
uv run python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"

docker compose up -d          # start Redis
uv run python manage.py migrate
uv run python manage.py createsuperuser
```

---

## Running

Four processes. Redis first; the rest in separate terminals.

```bash
docker compose up -d                                  # Redis          (once)
uv run python manage.py runserver                     # web            http://127.0.0.1:8000
uv run celery -A config worker -l info --pool=solo    # background jobs
uv run celery -A config beat -l info                  # scheduled jobs
./bin/tailwindcss -i static/src/app.css -o static/dist/app.css --watch   # CSS, while editing templates
```

`--pool=solo` is **required on Windows** — Celery's default prefork pool does not work there.

To work without Docker running, set `CELERY_EAGER=True` in `.env`. Tasks then execute inline in the
web process. Convenient, but it does not exercise the real broker — don't trust it for debugging
queue behavior.

---

## Development

```bash
uv run pytest                          # tests
uv run pytest --cov                    # with coverage
uv run ruff check . && uv run ruff format .
uv run python manage.py check          # system checks
uv run python manage.py check --deploy --settings=config.settings.prod
```

Settings are split. `manage.py` defaults to `config.settings.dev`; `wsgi.py`/`asgi.py` default to
`config.settings.prod`; pytest uses `config.settings.test`.

---

## Layout

```
config/            Django project — split settings, Celery app, root URLs
apps/              core · accounts · projects · tasks · reviews · notifications · dashboard
templates/         base + per-app templates; partials/ holds HTMX fragments
static/            src/ (Tailwind input) · dist/ (built CSS) · vendor/ (pinned JS)
media/             uploaded screenshots (gitignored)
references/        architecture.md, todo.md, ADRs
tests/             pytest suite
.claude/           Claude Code project state — see .claude/README.md
```

---

## Notes

- **Redis** runs in Docker only; the app, worker, and beat all run on the host under `uv run`.
  `docker compose down -v` wipes queued tasks and the cache.
- **Redis must be up before you log in.** Sessions use `cached_db`, so signing in without Redis
  raises a connection error instead of failing gracefully. If auth breaks for no obvious reason,
  check `docker compose ps` — the container does not restart itself after a machine reboot unless
  Docker Desktop starts on login.
- **SQLite** is written by both the web process and the worker, so WAL + a busy timeout are applied
  on every connection ([apps/core/apps.py](apps/core/apps.py)). The schema is kept Postgres-portable.
- **Screenshots are not public files.** `MEDIA_URL` is served directly in dev only; production
  serves uploads through a permission-checked view.
- **Django 5.2 LTS / Python 3.13** — `requires-python` is capped at `<3.14` deliberately, since
  Django 5.2 does not support 3.14.
