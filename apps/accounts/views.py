"""Authentication views: register, verify, login, logout, password reset."""

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout, update_session_auth_hash
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.core import ratelimit
from apps.core.models import AuditAction, record_audit

from . import throttle
from .forms import (
    EmailLoginForm,
    PasswordResetRequestForm,
    RegistrationForm,
    ResendVerificationForm,
    SetPasswordForm,
)
from .models import EmailVerificationToken, PasswordResetToken
from .services import client_ip, send_password_reset_email, send_verification_email

User = get_user_model()
logger = logging.getLogger("security")

HOUR = 60 * 60


def _remote_ip(request):
    # REMOTE_ADDR, not client_ip(): X-Forwarded-For is client-supplied (see login).
    return request.META.get("REMOTE_ADDR") or "unknown"


def _may_send_account_email(request, email):
    """Password-reset and verification mail: limited per address and per IP, so
    the form can't be used to flood someone's inbox or our mail server. Both
    counters move on every request, existing account or not, and the visitor
    sees the same page either way — nothing here reveals whether an account exists."""
    by_address = ratelimit.allow(
        f"account-mail:email:{throttle.email_fingerprint(email)}",
        settings.ACCOUNT_EMAILS_PER_ADDRESS_PER_HOUR,
        HOUR,
    )
    by_ip = ratelimit.allow(
        f"account-mail:ip:{_remote_ip(request)}", settings.ACCOUNT_EMAILS_PER_IP_PER_HOUR, HOUR
    )
    if not (by_address and by_ip):
        logger.warning(
            "Account email limit reached (address=%s, ip=%s) from %s",
            not by_address,
            not by_ip,
            _remote_ip(request),
        )
        return False
    return True


@require_http_methods(["GET", "POST"])
@never_cache
def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    form = RegistrationForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        if not ratelimit.allow(
            f"register:ip:{_remote_ip(request)}", settings.REGISTRATIONS_PER_IP_PER_HOUR, HOUR
        ):
            logger.warning("Registration limit reached from %s", _remote_ip(request))
            form.add_error(
                None, "Too many new accounts from your network in the last hour. Try again later."
            )
            return render(request, "accounts/register.html", {"form": form}, status=429)
        user = form.save()
        send_verification_email(user, request)
        logger.info("Registration: user %s created from %s", user.pk, client_ip(request))
        return render(request, "accounts/verification_sent.html", {"email": user.email})

    return render(request, "accounts/register.html", {"form": form})


@require_http_methods(["GET"])
@never_cache
def verify_email(request, token):
    """Consume a verification token, activate the account, and sign the user in.

    Auto-login is safe here: possession of the emailed token already proves
    control of the mailbox, which is exactly what a password reset proves.
    """
    verification = EmailVerificationToken.verify(token)

    if verification is None or not verification.consume():
        # Wrong, expired, and already-used tokens are indistinguishable on
        # purpose — the response must not reveal which links ever existed.
        return render(request, "accounts/verification_invalid.html", status=400)

    user = verification.user
    if not user.is_email_verified:
        user.mark_email_verified()

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    logger.info("Email verified and session started for user %s", user.pk)
    messages.success(request, "Your email is verified. Welcome.")
    return redirect("dashboard:home")


@require_http_methods(["GET", "POST"])
@never_cache
def resend_verification(request):
    form = ResendVerificationForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        user = User.objects.filter(email__iexact=email, email_verified_at__isnull=True).first()
        allowed = _may_send_account_email(request, email)
        if user is not None and allowed:
            send_verification_email(user, request)
        else:
            logger.info("Verification resend requested for a non-pending address")
        # Same response either way: whether an address has a pending account is
        # not something an anonymous visitor gets to learn.
        return render(request, "accounts/verification_sent.html", {"email": email})

    return render(request, "accounts/resend_verification.html", {"form": form})


def _safe_next(request):
    """The ?next= target, only if it stays on this site.

    Unchecked, `?next=https://evil.example` turns a genuine sign-in into a
    phishing hand-off: the user authenticates here and lands on a look-alike.
    """
    target = request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return None


@require_http_methods(["GET", "POST"])
@never_cache
def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    form = EmailLoginForm(request, data=request.POST or None)
    show_resend = False

    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()
        # REMOTE_ADDR, not client_ip(): X-Forwarded-For is client-supplied, and
        # trusting it here would let an attacker pick a fresh IP per request.
        # Behind a proxy, set REMOTE_ADDR from the proxy's header in middleware.
        ip = request.META.get("REMOTE_ADDR")

        if email and throttle.is_locked(email, ip):
            # Refused before the password is looked at: no signal either way.
            logger.warning("Login refused while locked: %r from %s", email, ip)
            return render(
                request,
                "accounts/login.html",
                {
                    "form": EmailLoginForm(request, initial={"email": email}),
                    "locked_minutes": throttle.window_minutes(),
                },
                status=429,
            )

        if form.is_valid():
            user = form.get_user()
            login(request, user)
            throttle.record_success(email)

            user.last_login_ip = client_ip(request)
            user.save(update_fields=["last_login_ip"])

            logger.info("Login succeeded for user %s", user.pk)
            return redirect(_safe_next(request) or "dashboard:home")

        codes = {error.code for error in form.non_field_errors().as_data()}
        logger.info("Login failed for %r from %s", email, ip)
        show_resend = "unverified" in codes

        # Only a wrong password counts. An unverified account with the right
        # password is not a guess, and an empty form is not an attempt.
        if "invalid_login" in codes and throttle.record_failure(email, ip):
            logger.warning("Login lockout started: %r from %s", email, ip)
            record_audit(
                AuditAction.LOGIN_LOCKED,
                request=request,
                email_hash=throttle.email_fingerprint(email),
                ip=ip or "",
            )

    return render(request, "accounts/login.html", {"form": form, "show_resend": show_resend})


@require_http_methods(["POST"])
def logout_view(request):
    """POST only. A GET logout can be triggered by any <img> tag on any page."""
    if request.user.is_authenticated:
        logger.info("Logout for user %s", request.user.pk)
    logout(request)
    messages.info(request, "You have been signed out.")
    return redirect("accounts:login")


@require_http_methods(["GET", "POST"])
@never_cache
def password_reset_request(request):
    form = PasswordResetRequestForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        user = User.objects.filter(email__iexact=email).first()
        allowed = _may_send_account_email(request, email)
        if user is not None and allowed:
            send_password_reset_email(user, request)
        else:
            logger.info("Password reset requested for unknown address from %s", client_ip(request))
        # Identical response regardless — otherwise this endpoint becomes an
        # account-existence oracle.
        return render(request, "accounts/password_reset_sent.html", {"email": email})

    return render(request, "accounts/password_reset_request.html", {"form": form})


@require_http_methods(["GET", "POST"])
@never_cache
def password_reset_confirm(request, token):
    reset = PasswordResetToken.verify(token)

    if reset is None:
        return render(request, "accounts/password_reset_invalid.html", status=400)

    form = SetPasswordForm(reset.user, request.POST or None)

    if request.method == "POST" and form.is_valid():
        # Burn the token inside the POST, not at GET time: the page may have sat
        # open for a while, and consuming it on render would strand the user.
        if not reset.consume():
            return render(request, "accounts/password_reset_invalid.html", status=400)

        user = form.save()

        # A reset proves mailbox control, which is what verification proves. An
        # account that never clicked its verification link is verified now.
        if not user.is_email_verified:
            user.mark_email_verified()

        update_session_auth_hash(request, user)
        logger.info("Password reset completed for user %s", user.pk)
        messages.success(request, "Your password has been changed. Please sign in.")
        return redirect("accounts:login")

    return render(request, "accounts/password_reset_confirm.html", {"form": form, "token": token})
