"""Background jobs shared by every app (hard rule 7).

Every task here takes plain values or IDs, is safe to run twice, and retries
with backoff. acks_late is on globally (settings), so a worker that dies
mid-task hands the job back rather than losing it — which is exactly why each
task must tolerate running again.
"""

import hashlib
import logging
import smtplib

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail

from apps.core.safecache import cache

logger = logging.getLogger(__name__)

#: How long a sent message is remembered, so a redelivered job doesn't resend it.
SENT_MEMORY_SECONDS = 24 * 60 * 60


def _sent_key(subject, body, recipient):
    digest = hashlib.sha256(f"{recipient}\0{subject}\0{body}".encode()).hexdigest()
    return f"email-sent:{digest}"


@shared_task(
    bind=True,
    autoretry_for=(smtplib.SMTPException, ConnectionError, TimeoutError),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=6,
    ignore_result=True,
)
def send_email(self, subject, body, recipient):
    """Send one plain-text email.

    The body is rendered by the caller, so the worker never needs the database
    and a token in the link is exactly the one the web request issued.
    Idempotent: the same message to the same person is sent once, even if the
    job is redelivered after the send but before the ack.
    """
    key = _sent_key(subject, body, recipient)
    # False = already sent. None = cache unavailable: send (a rare duplicate beats a lost email).
    if cache.add(key, 1, SENT_MEMORY_SECONDS) is False:
        logger.info("Skipping duplicate email to %s: %s", recipient, subject)
        return False
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )
    except Exception:
        cache.delete(key)  # not sent: let the retry through
        raise
    return True
