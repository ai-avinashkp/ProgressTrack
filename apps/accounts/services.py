"""Account side effects: token issue + outbound email.

Kept out of the views so Phase 8 can move the send behind a Celery task by
changing these functions only.

In dev, EMAIL_BACKEND is the console backend — every message below is printed to
the runserver terminal in full, which is how verification and reset links are
retrieved without an SMTP server.
"""

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.urls import reverse

from .models import EmailVerificationToken, PasswordResetToken

logger = logging.getLogger("security")


def client_ip(request):
    """Best-effort client IP, for the token audit fields.

    X-Forwarded-For is client-controlled and trustworthy only behind a proxy that
    overwrites it. Recorded as a hint for investigation, never for authorization.
    """
    if request is None:
        return None
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _absolute(request, path):
    if request is not None:
        return request.build_absolute_uri(path)
    return f"http://localhost:8000{path}"


def _send(subject, template, context, recipient):
    body = render_to_string(template, context)
    # Plain text only. The console backend dumps the entire MIME payload, and a
    # multipart/alternative message buries the link in quoted-printable HTML —
    # which defeats the point of a terminal-based backend.
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[recipient],
        fail_silently=False,
    )


def send_verification_email(user, request=None):
    """Issue a fresh verification token and email the link.

    Issuing invalidates any previous unused token, so an older link that was
    forwarded or leaked stops working.
    """
    _token, raw = EmailVerificationToken.issue(user, ip=client_ip(request))
    url = _absolute(request, reverse("accounts:verify_email", args=[raw]))

    _send(
        subject="Verify your email address",
        template="accounts/email/verify_email.txt",
        context={
            "user": user,
            "verify_url": url,
            "expiry_hours": EmailVerificationToken.lifetime_hours,
        },
        recipient=user.email,
    )
    logger.info("Verification email issued for user %s", user.pk)


def send_password_reset_email(user, request=None):
    _token, raw = PasswordResetToken.issue(user, ip=client_ip(request))
    url = _absolute(request, reverse("accounts:password_reset_confirm", args=[raw]))

    _send(
        subject="Reset your password",
        template="accounts/email/password_reset.txt",
        context={
            "user": user,
            "reset_url": url,
            "expiry_hours": PasswordResetToken.lifetime_hours,
        },
        recipient=user.email,
    )
    logger.info("Password reset email issued for user %s", user.pk)
