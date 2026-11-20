"""Login lockout: LOGIN_FAILURE_LIMIT failures in LOGIN_FAILURE_WINDOW_SECONDS,
counted per email address *and* per client IP, in the Redis cache.

Either counter alone is trivially sidestepped — one IP spraying many accounts
beats a per-email limit, many IPs on one account beat a per-IP limit — so a
login is refused while either is over the limit.

Design points:

- **No account enumeration.** Counting happens for any submitted address,
  existing or not, so a locked response says nothing about whether the account
  is real. The email key is a hash, so the cache never holds address lists.
- **Refused before the password is checked.** A locked attempt costs an
  attacker a request but gives no signal about the password.
- **Fixed window from the first failure.** `cache.add` sets the expiry once;
  later failures only increment. Simple, and a lockout always ends on time.
- **Success clears the email counter, not the IP counter.** Otherwise one
  valid account would let an attacker reset their IP budget at will.
"""

import hashlib

from django.conf import settings
from django.core.cache import cache


def email_fingerprint(email):
    """Stable, non-reversible id for an address — for keys and the audit log,
    which must not become a list of addresses someone tried."""
    return hashlib.sha256((email or "").strip().lower().encode()).hexdigest()


def _email_key(email):
    return f"login-fail:email:{email_fingerprint(email)}"


def _ip_key(ip):
    return f"login-fail:ip:{ip or 'unknown'}"


def _bump(key):
    window = settings.LOGIN_FAILURE_WINDOW_SECONDS
    cache.add(key, 0, timeout=window)
    try:
        return cache.incr(key)
    except ValueError:  # expired between add() and incr()
        cache.set(key, 1, timeout=window)
        return 1


def is_email_locked(email):
    return (cache.get(_email_key(email)) or 0) >= settings.LOGIN_FAILURE_LIMIT


def is_locked(email, ip):
    limit = settings.LOGIN_FAILURE_LIMIT
    return is_email_locked(email) or (cache.get(_ip_key(ip)) or 0) >= limit


def record_failure(email, ip):
    """Count a failed attempt. Returns True if this one tipped either counter over."""
    limit = settings.LOGIN_FAILURE_LIMIT
    by_email = _bump(_email_key(email))
    by_ip = _bump(_ip_key(ip))
    return by_email == limit or by_ip == limit


def record_success(email):
    cache.delete(_email_key(email))


def unlock(email=None, ip=None):
    """Clear counters early — for an administrator helping a locked-out user."""
    if email:
        cache.delete(_email_key(email))
    if ip:
        cache.delete(_ip_key(ip))


def window_minutes():
    return max(1, settings.LOGIN_FAILURE_WINDOW_SECONDS // 60)
