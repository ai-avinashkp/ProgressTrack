from django.apps import AppConfig
from django.db.backends.signals import connection_created
from django.dispatch import receiver


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"


@receiver(connection_created)
def configure_sqlite(sender, connection, **kwargs):
    """Apply SQLite pragmas on every new connection.

    Both the web process and the Celery worker write to this database. Without
    WAL a reader blocks a writer, and without busy_timeout a concurrent write
    raises "database is locked" instead of waiting. Neither is optional here.

    Django also does not enforce foreign keys on SQLite unless asked, so a bad
    FK would pass silently in dev and fail loudly on Postgres later.
    """
    if connection.vendor != "sqlite":
        return

    with connection.cursor() as cursor:
        # WAL is a persistent property of the database file rather than the
        # connection, but re-setting it is idempotent and cheap.
        cursor.execute("PRAGMA journal_mode = WAL;")
        cursor.execute("PRAGMA synchronous = NORMAL;")
        cursor.execute("PRAGMA busy_timeout = 5000;")
        cursor.execute("PRAGMA foreign_keys = ON;")
