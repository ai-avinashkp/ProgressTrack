"""Phase 0 gate: the project is wired together correctly.

These are deliberately boring. They exist so that a broken settings split, a
missing app, or a silently-dropped SQLite pragma fails here rather than three
phases later.
"""

import pytest
from django.conf import settings
from django.db import connection


def test_settings_module_is_test():
    assert settings.SETTINGS_MODULE == "config.settings.test"


def test_all_local_apps_are_installed():
    expected = {
        "apps.core",
        "apps.accounts",
        "apps.projects",
        "apps.tasks",
        "apps.reviews",
        "apps.notifications",
        "apps.dashboard",
    }
    assert expected <= set(settings.INSTALLED_APPS)


def test_celery_runs_eagerly_in_tests():
    """Tasks must execute inline so their side effects are assertable."""
    assert settings.CELERY_TASK_ALWAYS_EAGER is True
    assert settings.CELERY_TASK_EAGER_PROPAGATES is True


def test_email_is_captured_not_sent():
    assert settings.EMAIL_BACKEND == "django.core.mail.backends.locmem.EmailBackend"


def test_timezone_support_is_on():
    """Employees are remote; every stored datetime must be timezone-aware."""
    assert settings.USE_TZ is True
    assert settings.TIME_ZONE == "UTC"


def test_assignment_rule_settings_are_present():
    """The tunable halves of the checks in architecture.md §7."""
    assert settings.MAX_ACTIVE_TASKS_PER_EMPLOYEE > 0
    assert settings.MAX_SCREENSHOTS_PER_UPDATE > 0
    assert settings.MAX_SCREENSHOT_BYTES > 0


@pytest.mark.django_db
def test_sqlite_foreign_keys_are_enforced():
    """Django does not enable FK enforcement on SQLite by default.

    Without this pragma a bad foreign key passes silently in dev and only fails
    once the schema reaches Postgres.
    """
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA foreign_keys;")
        assert cursor.fetchone()[0] == 1


@pytest.mark.django_db
def test_sqlite_busy_timeout_is_set():
    """Both the web process and the worker write to this database.

    Without a busy timeout a concurrent write raises "database is locked"
    instead of waiting for the other writer to finish.
    """
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA busy_timeout;")
        assert cursor.fetchone()[0] == 5000
