"""Account side effects: token issue + outbound email.

Tokens are issued and messages rendered here, in the request; the send itself
runs on the Celery worker. In dev, EMAIL_BACKEND is the console backend — every
message is printed in full to the *worker's* terminal (or runserver's, if
CELERY_TASK_ALWAYS_EAGER is set), which is how verification and reset links are
retrieved without an SMTP server.
"""

import logging

from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.timezone import now

from apps.core.models import AuditAction, record_audit
from apps.core.queue import enqueue
from apps.core.tasks import send_email

from .models import EmailVerificationToken, PasswordResetToken, Profile, Role, User

logger = logging.getLogger("security")

#: How long an administrator's invitation link stays valid.
INVITE_TOKEN_HOURS = 72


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
    """Render here, send from the worker (apps.core.tasks.send_email).

    A slow or unreachable mail server must not hang the request. The body is
    rendered now, so the worker needs no database and the link carries exactly
    the token this request issued. Plain text only: the console backend dumps
    the whole MIME payload, and an HTML alternative buries the link in
    quoted-printable.
    """
    body = render_to_string(template, context)
    enqueue(send_email, subject, body, recipient)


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


def send_invite_email(user, invited_by, request=None):
    """Email a set-your-password link to an administrator-created account.

    It is a password-reset token with a longer life: setting the password is
    what proves the mailbox, and password_reset_confirm already verifies and
    activates an unverified account on success.
    """
    _token, raw = PasswordResetToken.issue(user, ip=client_ip(request), hours=INVITE_TOKEN_HOURS)
    url = _absolute(request, reverse("accounts:password_reset_confirm", args=[raw]))

    _send(
        subject="You've been invited to ProgressTrack",
        template="accounts/email/invite.txt",
        context={
            "user": user,
            "invited_by": invited_by,
            "invite_url": url,
            "expiry_hours": INVITE_TOKEN_HOURS,
        },
        recipient=user.email,
    )
    logger.info("Invitation issued for user %s by %s", user.pk, invited_by.pk)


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


# ---------------------------------------------------------------------------
# People management (administrators). Callers have passed the policy check;
# these functions perform and record the change, they do not authorize it.
# ---------------------------------------------------------------------------


def _staff_flag(role, user):
    """Django-admin access follows the ADMIN role, except for real superusers."""
    return user.is_superuser or role == Role.ADMIN


@transaction.atomic
def invite_user(*, email, full_name, role, manager, job_title, actor, request=None):
    """Create an account on someone's behalf and email them a set-password link.

    The account starts exactly like a self-registered one — inactive, unverified,
    no usable password — so nothing about it works until the invitee proves the
    mailbox is theirs.
    """
    user = User.objects.create_user(
        email=email, password=None, full_name=full_name, role=role, manager=manager
    )
    user.is_staff = _staff_flag(role, user)
    user.save(update_fields=["is_staff"])
    Profile.objects.update_or_create(user=user, defaults={"job_title": job_title})

    record_audit(
        AuditAction.USER_CREATED,
        actor=actor,
        target=user,
        request=request,
        role=role,
        reports_to=str(manager) if manager else "",
    )
    resend_invite(user, actor, request)
    return user


def resend_invite(user, actor, request=None):
    send_invite_email(user, invited_by=actor, request=request)
    record_audit(AuditAction.INVITE_SENT, actor=actor, target=user, request=request)


def change_role(user, new_role, actor, request=None):
    previous = user.get_role_display()
    if user.role == new_role:
        return False
    user.role = new_role
    user.is_staff = _staff_flag(new_role, user)
    user.save(update_fields=["role", "is_staff"])  # signal moves the Group
    record_audit(
        AuditAction.ROLE_CHANGED,
        actor=actor,
        target=user,
        request=request,
        previous=previous,
        new=user.get_role_display(),
    )
    return True


def change_manager(user, new_manager, actor, request=None, reason=""):
    previous = user.manager
    if (previous and previous.pk) == (new_manager and new_manager.pk):
        return False
    user.manager = new_manager
    user.save(update_fields=["manager"])
    record_audit(
        AuditAction.REPORTING_LINE_CHANGED,
        actor=actor,
        target=user,
        request=request,
        previous=str(previous) if previous else "",
        new=str(new_manager) if new_manager else "",
        reason=reason,
    )
    return True


def responsibilities(user):
    """What would be left without an owner if `user` stopped working today."""
    from apps.projects.models import Project
    from apps.tasks.models import CLOSED_STATUSES, Task

    return {
        "reports": list(user.reports.order_by("full_name")),
        "projects": list(Project.objects.filter(owner=user).order_by("code")),
        "open_tasks": Task.objects.filter(
            assignments__employee=user, assignments__unassigned_at__isnull=True
        )
        .exclude(status__in=CLOSED_STATUSES)
        .distinct()
        .count(),
    }


def vacancies():
    """Work whose accountable person can no longer act.

    Hand-over on deactivation prevents these, but the Django admin's bulk
    deactivate (or a raw data fix) can still produce them, so they are surfaced
    rather than assumed away.
    """
    from apps.projects.models import Project

    return {
        "orphaned_reports": User.objects.filter(
            is_active=True, manager__is_active=False, manager__email_verified_at__isnull=False
        ).select_related("manager"),
        "orphaned_projects": Project.objects.filter(owner__is_active=False).select_related("owner"),
    }


@transaction.atomic
def hand_over(leaver, successor, actor, request=None, reports=None, projects=None, leaving=False):
    """Move `leaver`'s direct reports and owned projects to `successor`.

    The pattern HR systems follow when a manager leaves: nobody is left
    reporting to an empty seat, and no project is left without someone
    accountable (architecture.md §6.4). Used when deactivating someone (all of
    it, `leaving=True`), and on its own to pass *chosen* people and projects
    from an interim cover to a permanent hire.

    When `leaving`, a successor promoted from among the leaver's own reports
    takes the leaver's place in the line: they report to whoever the leaver did.
    Without it the successor's own line is left alone — an interim director
    handing a team to a new manager keeps that manager as their report.
    """
    from apps.projects.models import Project
    from apps.projects.services import change_owner

    reason = "deactivation" if leaving else "handover"
    if reports is None:
        reports = list(leaver.reports.all())
    if projects is None:
        projects = list(Project.objects.filter(owner=leaver))

    moved = 0
    for report in reports:
        if report.pk != successor.pk:
            moved += change_manager(report, successor, actor, request, reason=reason)

    if leaving and successor.manager_id == leaver.pk:
        change_manager(successor, leaver.manager, actor, request, reason=reason)

    owned = 0
    for project in projects:
        owned += change_owner(project, successor, actor=actor, request=request)

    return {"reports": moved, "projects": owned}


@transaction.atomic
def deactivate_user(user, actor, successor=None, request=None):
    """Switch an account off. Reversible — nothing is deleted.

    Their assignments stay as history; policy._active() is what stops them
    acting. Outstanding links are burned so an old invitation or reset email
    cannot bring the account back.
    """
    handed = hand_over(user, successor, actor, request, leaving=True) if successor else {}
    open_tasks = responsibilities(user)["open_tasks"]

    user.is_active = False
    user.deactivated_at = now()
    user.save(update_fields=["is_active", "deactivated_at"])
    EmailVerificationToken.revoke_all(user)
    PasswordResetToken.revoke_all(user)

    record_audit(
        AuditAction.USER_DEACTIVATED,
        actor=actor,
        target=user,
        request=request,
        successor=str(successor) if successor else "",
        reports_moved=handed.get("reports", 0),
        projects_moved=handed.get("projects", 0),
        open_tasks_left=open_tasks,
    )
    return handed


def reactivate_user(user, actor, request=None):
    """Undo a deactivation. An account that never set its password stays
    pending — reactivating it only makes a fresh invitation possible."""
    user.deactivated_at = None
    user.is_active = user.is_email_verified
    user.save(update_fields=["is_active", "deactivated_at"])
    record_audit(AuditAction.USER_REACTIVATED, actor=actor, target=user, request=request)
