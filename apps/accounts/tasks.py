"""Scheduled account housekeeping."""

from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db.models import Q
from django.utils.timezone import now

from .models import EmailVerificationToken, PasswordResetToken


@shared_task(ignore_result=True)
def purge_expired_tokens():
    """Daily. Delete verification and reset tokens that were used or expired
    more than TOKEN_RETENTION_DAYS ago.

    Only hashes are stored, so this is tidiness rather than secrecy; the short
    retention keeps recent ones for investigating a suspicious reset. The audit
    log, not this table, is the long-term record.
    """
    cutoff = now() - timedelta(days=settings.TOKEN_RETENTION_DAYS)
    finished = Q(used_at__lt=cutoff) | Q(expires_at__lt=cutoff)
    removed = 0
    for model in (EmailVerificationToken, PasswordResetToken):
        count, _ = model.objects.filter(finished).delete()
        removed += count
    return removed
