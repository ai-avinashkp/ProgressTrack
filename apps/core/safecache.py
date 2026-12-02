"""A cache that fails soft.

Redis is the cache here, configured `noeviction` with a 256 MB cap (CLAUDE.md):
when it is full, writes are refused rather than silently evicting a queued job,
and when it is down, every call raises. Neither should take the site with it.

`FailSoftCache` wraps a Django cache: a failing read is a miss, a failing write
is skipped, and each failure is logged once per minute per operation so a full
or dead Redis is loud in the logs without flooding them. Anything that would be
*wrong* rather than merely slower without the cache — a rate limit — decides
for itself what a miss means (see apps/core/ratelimit.py).

Used by: sessions (apps/core/sessions.py), rate limits, email de-duplication,
and the digest's once-a-day marker. The admin health check deliberately uses
the raw cache: it exists to notice exactly this.
"""

import logging
import time

from django.core.cache import cache as default_cache

logger = logging.getLogger("security")

#: Seconds between repeated log lines for the same failing operation.
LOG_EVERY = 60
_last_logged = {}


def _report(operation, exc):
    now = time.monotonic()
    if now - _last_logged.get(operation, -LOG_EVERY) >= LOG_EVERY:
        _last_logged[operation] = now
        logger.warning(
            "Cache %s failed (%s: %s); carrying on without it", operation, type(exc).__name__, exc
        )


class FailSoftCache:
    """The subset of the cache API this project uses, never raising."""

    def __init__(self, backend):
        self._backend = backend

    def __getattr__(self, name):  # anything not wrapped behaves as the backend does
        return getattr(self._backend, name)

    # -- reads: a failure is a miss ---------------------------------------
    def get(self, key, default=None, version=None):
        try:
            return self._backend.get(key, default, version=version)
        except Exception as exc:
            _report("get", exc)
            return default

    def has_key(self, key, version=None):
        try:
            return self._backend.has_key(key, version=version)
        except Exception as exc:
            _report("has_key", exc)
            return False

    def __contains__(self, key):
        return self.has_key(key)

    async def aget(self, key, default=None, version=None):
        try:
            return await self._backend.aget(key, default, version=version)
        except Exception as exc:
            _report("get", exc)
            return default

    async def ahas_key(self, key, version=None):
        try:
            return await self._backend.ahas_key(key, version=version)
        except Exception as exc:
            _report("has_key", exc)
            return False

    # -- writes: a failure is skipped -------------------------------------
    def set(self, key, value, timeout=None, version=None):
        try:
            self._backend.set(key, value, timeout, version=version)
        except Exception as exc:
            _report("set", exc)

    def add(self, key, value, timeout=None, version=None):
        """True if added. On failure: None — neither "added" nor "already there"."""
        try:
            return self._backend.add(key, value, timeout, version=version)
        except Exception as exc:
            _report("add", exc)
            return None

    def incr(self, key, delta=1, version=None):
        """The new value; ValueError if missing (as Django does); None on failure."""
        try:
            return self._backend.incr(key, delta, version=version)
        except ValueError:
            raise
        except Exception as exc:
            _report("incr", exc)
            return None

    def delete(self, key, version=None):
        try:
            return self._backend.delete(key, version=version)
        except Exception as exc:
            _report("delete", exc)
            return False

    async def aset(self, key, value, timeout=None, version=None):
        try:
            await self._backend.aset(key, value, timeout, version=version)
        except Exception as exc:
            _report("set", exc)

    async def adelete(self, key, version=None):
        try:
            return await self._backend.adelete(key, version=version)
        except Exception as exc:
            _report("delete", exc)
            return False


cache = FailSoftCache(default_cache)
