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

uv · Python 3.13 · Django 5.2 LTS · SQLite (WAL) · Redis 7 · Celery 5 + beat
Django templates + HTMX + Alpine.js (CSP build) · hand-written CSS · EasyMDE
`markdown-it-py` + `nh3` · Pillow · pytest-django · ruff

**No Node, no build step.** There is no `package.json`, no `node_modules`, and nothing to compile.
CSS is a hand-written `static/css/app.css`; HTMX and Alpine are vendored into `static/vendor/`
(versions and hashes in [references/vendor-versions.md](references/vendor-versions.md)).

---

## How it runs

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

Nothing is containerized. Redis is a system service; Django, the worker, and beat run under
`uv run`. Redis logical DBs: `0` Celery broker · `1` Celery results · `2` cache, sessions, and
rate limits. Full design in [references/architecture.md §3](references/architecture.md#3-runtime-topology).

---

## Prerequisites

- [uv](https://docs.astral.sh/uv/) — manages Python 3.13 and all dependencies
- Linux (developed on Ubuntu 24.04 under WSL2)
- Redis 7 as a system service, configured for the Celery broker:

  ```bash
  sudo apt install -y redis-server
  sudo mkdir -p /etc/redis/redis.conf.d
  printf 'appendonly yes\nappendfsync everysec\nmaxmemory 256mb\nmaxmemory-policy noeviction\n' \
    | sudo tee /etc/redis/redis.conf.d/epp.conf
  echo 'include /etc/redis/redis.conf.d/*.conf' | sudo tee -a /etc/redis/redis.conf
  sudo systemctl restart redis-server
  redis-cli config get maxmemory-policy   # -> noeviction
  ```

  `appendonly` keeps queued tasks across a restart; `noeviction` means Redis never silently drops
  a queued task to free memory. The default config binds to loopback only — keep it that way, there
  is no auth.

---

## Setup

```bash
git clone <repo> && cd App-EmployeeProjectProgress

uv sync                       # installs Python 3.13 + all dependencies

cp .env.example .env          # then set DJANGO_SECRET_KEY:
uv run python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"

redis-cli ping                # PONG — Redis must be up first
uv run python manage.py migrate
uv run python manage.py createsuperuser
```

---

## Running

Redis runs as a system service and starts with the OS. The rest go in separate terminals.

```bash
uv run python manage.py runserver                     # web            http://127.0.0.1:8000
uv run celery -A config worker -l info                # background jobs
uv run celery -A config beat -l info                  # scheduled jobs
```

To work without the worker running, set `CELERY_EAGER=True` in `.env`. Tasks then execute inline in the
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
static/            css/app.css (theme + components) · js/ (our scripts) · vendor/ (pinned JS)
media/             uploaded screenshots (gitignored)
references/        architecture.md, todo.md, ADRs
tests/             pytest suite
.claude/           Claude Code project state — see .claude/README.md
```

---

## Notes

- **Redis** is the only infrastructure; the app, worker, and beat all run under `uv run`.
  `redis-cli flushall` wipes queued tasks and the cache — only when that is the intent.
- **Redis must be up before you log in.** Sessions use `cached_db`, so signing in without Redis
  raises a connection error instead of failing gracefully. If auth breaks for no obvious reason,
  check `systemctl status redis-server`.
- **WSL:** keep the repo on the Linux filesystem (`~/projects/...`), not under `/mnt/c` or `/mnt/d`
  — file access across the Windows boundary is several times slower and breaks file watching.
- **SQLite** is written by both the web process and the worker, so WAL + a busy timeout are applied
  on every connection ([apps/core/apps.py](apps/core/apps.py)). The schema is kept Postgres-portable.
- **Screenshots are not public files.** `MEDIA_URL` is served directly in dev only; production
  serves uploads through a permission-checked view.
- **Django 5.2 LTS / Python 3.13** — `requires-python` is capped at `<3.14` deliberately, since
  Django 5.2 does not support 3.14.
