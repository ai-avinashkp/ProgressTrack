"""Session engine: Django's cached_db, with a cache that fails soft.

cached_db reads sessions from Redis and falls back to the database on a miss,
but in Django 5.2 only its save path tolerates a cache *error*: loading
(re-caching after a miss), the existence check run when a session is created,
and delete all raise. With Redis down that made every sign-in a 500.

Here the cache is wrapped in FailSoftCache, so a dead or full Redis is just a
miss: sessions are read from and written to the database, and nobody is
signed out. The database row was always the source of truth.

    SESSION_ENGINE = "apps.core.sessions"
"""

from django.contrib.sessions.backends.cached_db import SessionStore as CachedDBStore

from .safecache import FailSoftCache


class SessionStore(CachedDBStore):
    def __init__(self, session_key=None):
        super().__init__(session_key)
        self._cache = FailSoftCache(self._cache)
