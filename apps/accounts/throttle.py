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
- **Redis down: fails open** (apps/core/ratelimit.py) — logged, and sign-in still works.
"""

import hashlib

from django.conf import settings

from apps.core import ratelimit


def email_fingerprint(email):
    """Stable, non-reversible id for an address — for keys and the audit log,
    which must not become a list of addresses someone tried."""
    return hashlib.sha256((email or "").strip().lower().encode()).hexdigest()


def _email_key(email):
    return f"login-fail:email:{email_fingerprint(email)}"


def _ip_key(ip):
    return f"login-fail:ip:{ip or 'unknown'}"


def _bump(key):
    return ratelimit.hit(key, settings.LOGIN_FAILURE_WINDOW_SECONDS)


def is_email_locked(email):
    return ratelimit.count(_email_key(email)) >= settings.LOGIN_FAILURE_LIMIT


def is_locked(email, ip):
    limit = settings.LOGIN_FAILURE_LIMIT
    return is_email_locked(email) or ratelimit.count(_ip_key(ip)) >= limit


def record_failure(email, ip):
    """Count a failed attempt. Returns True if this one tipped either counter over."""
    limit = settings.LOGIN_FAILURE_LIMIT
    by_email = _bump(_email_key(email))
    by_ip = _bump(_ip_key(ip))
    return by_email == limit or by_ip == limit


def record_success(email):
    ratelimit.clear(_email_key(email))


def unlock(email=None, ip=None):
    """Clear counters early — for an administrator helping a locked-out user."""
    if email:
        ratelimit.clear(_email_key(email))
    if ip:
        ratelimit.clear(_ip_key(ip))


def window_minutes():
    return max(1, settings.LOGIN_FAILURE_WINDOW_SECONDS // 60)
