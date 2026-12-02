"""Fixed-window counters in Redis — the one implementation behind every limit:
sign-in lockout (accounts/throttle.py), sign-ups, password-reset and
verification emails (accounts/views.py), and update submissions (tasks/updates.py).

The window starts at the first hit (`add` sets the expiry once; later hits only
increment), so a limit always lifts on time.

**If Redis is unavailable, limits fail open**: the request is allowed and the
failure is logged (apps/core/safecache.py). Failing closed would turn a cache
outage into "nobody can sign in or register"; the account-level defences —
Argon2's cost per password guess, single-use expiring tokens — still hold
without the counters.
"""

from .safecache import cache


def hit(key, window):
    """Count one event. Returns the count in this window, or 0 if Redis is unavailable."""
    added = cache.add(key, 0, timeout=window)
    if added is None:
        return 0
    try:
        value = cache.incr(key)
    except ValueError:  # expired between add() and incr()
        cache.set(key, 1, timeout=window)
        return 1
    return value or 0


def count(key):
    return cache.get(key) or 0


def clear(key):
    cache.delete(key)


def allow(key, limit, window):
    """Count this attempt and say whether it is within the limit."""
    return hit(key, window) <= limit
