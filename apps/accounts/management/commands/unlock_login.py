"""Clear a sign-in lockout from the terminal.

    uv run python manage.py unlock_login --email someone@example.com
    uv run python manage.py unlock_login --ip 203.0.113.7

The People page has a button for the per-email case; this also covers IPs.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts import throttle
from apps.core.models import AuditAction, record_audit


class Command(BaseCommand):
    help = "Clear the failed-sign-in counters for an email address and/or an IP."

    def add_arguments(self, parser):
        parser.add_argument("--email")
        parser.add_argument("--ip")

    def handle(self, *args, email=None, ip=None, **options):
        if not (email or ip):
            raise CommandError("Give --email, --ip, or both.")
        throttle.unlock(email=email, ip=ip)
        record_audit(
            AuditAction.LOGIN_UNLOCKED,
            email_hash=throttle.email_fingerprint(email) if email else "",
            ip=ip or "",
            via="manage.py unlock_login",
        )
        self.stdout.write(self.style.SUCCESS("Cleared."))
