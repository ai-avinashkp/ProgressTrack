"""Celery application.

Run on Windows with --pool=solo; the default prefork pool does not work there.

    uv run celery -A config worker -l info --pool=solo
    uv run celery -A config beat -l info
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("epp")

# All CELERY_* settings live in config/settings/base.py.
app.config_from_object("django.conf:settings", namespace="CELERY")

# Picks up tasks.py in every installed app.
app.autodiscover_tasks()


@app.task(bind=True, ignore_result=True)
def debug_task(self):
    """Smoke test that the worker is reachable: `debug_task.delay()`."""
    print(f"Request: {self.request!r}")
