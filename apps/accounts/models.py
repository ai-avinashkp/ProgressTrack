"""User, roles, profile, and single-use auth tokens.

Authentication is email + password; there are no usernames. See
references/architecture.md §5.1 and §6.1.
"""

import hashlib
import secrets
import zoneinfo
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.core.exceptions import ValidationError
from django.db import models

# Imported as a bare name on purpose: User.timezone is a model field, and
# `from django.utils import timezone` would be shadowed inside the class body.
from django.utils.timezone import now

from apps.core.models import TimeStampedModel, UUIDModel

TOKEN_BYTES = 32


class Role(models.TextChoices):
    EMPLOYEE = "EMPLOYEE", "Employee"
    MANAGER = "MANAGER", "Manager / Lead"
    DIRECTOR = "DIRECTOR", "Director / Senior manager"
    ADMIN = "ADMIN", "Administrator / Developer"


#: Seniority, for reporting-line checks only. Authorization never compares
#: ranks — it asks apps/core/policy.py, which knows *what* each role may do.
ROLE_RANK = {Role.EMPLOYEE: 0, Role.MANAGER: 1, Role.DIRECTOR: 2, Role.ADMIN: 3}

#: Roles that can be accountable for a project.
OWNER_ROLES = frozenset({Role.MANAGER, Role.DIRECTOR, Role.ADMIN})

_org_chart_version = 0


def org_chart_version():
    """Bumped by signals on every User save/delete (see signals.py).

    Invalidates memoised reporting chains. Per process, which is enough: the
    memo lives on a single request's user object. A queryset .update() of
    `manager` bypasses signals — nothing in the app does that, and the admin
    edits reporting lines through save().
    """
    return _org_chart_version


def bump_org_chart_version():
    global _org_chart_version
    _org_chart_version += 1


def validate_timezone(value):
    if value not in zoneinfo.available_timezones():
        raise ValidationError(f"{value!r} is not a known IANA timezone.")


class UserManager(BaseUserManager):
    """Email-based user creation.

    New accounts are inactive and unverified by default. Activation happens only
    by clicking the emailed verification link — see AccountService.
    """

    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("An email address is required.")

        # normalize_email only lowercases the domain. Lowercasing the whole
        # address is what actually makes `unique=True` mean what users expect —
        # otherwise Alice@x.com and alice@x.com are two accounts.
        email = self.normalize_email(email).lower()

        user = self.model(email=email, **extra)
        user.set_password(password)
        user.full_clean(exclude=["password"])
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("role", Role.EMPLOYEE)
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        extra.setdefault("is_active", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("role", Role.ADMIN)
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("is_active", True)
        # A superuser created at the console has proven control of the machine,
        # not of the mailbox — but requiring them to click a link printed to
        # their own terminal is pure friction. Mark it verified.
        extra.setdefault("email_verified_at", now())

        if extra["is_staff"] is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra["is_superuser"] is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self._create_user(email, password, **extra)


class User(UUIDModel, AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(unique=True, db_index=True)
    full_name = models.CharField(max_length=150)

    # Denormalized fast path for UI and policy checks. Django Groups remain the
    # authority on what a role may actually do — sync_roles keeps them aligned.
    role = models.CharField(
        max_length=16, choices=Role.choices, default=Role.EMPLOYEE, db_index=True
    )

    # Employees are remote. Store UTC, render in the viewer's zone.
    timezone = models.CharField(max_length=64, default="UTC", validators=[validate_timezone])

    manager = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reports",
        help_text="Reporting line. Set by an administrator.",
    )

    # False until the emailed verification link is clicked.
    is_active = models.BooleanField(default=False)
    is_staff = models.BooleanField(default=False)
    email_verified_at = models.DateTimeField(null=True, blank=True)

    # Set by an administrator. Distinguishes "switched off on purpose" from
    # "never finished signing up" — both are is_active=False, but only the
    # second may be activated by following an emailed link.
    deactivated_at = models.DateTimeField(null=True, blank=True)

    date_joined = models.DateTimeField(default=now)
    last_login_ip = models.GenericIPAddressField(null=True, blank=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        ordering = ["full_name", "email"]
        permissions = [
            ("manage_roles", "Can change a user's role"),
            ("deactivate_user", "Can deactivate a user account"),
            ("view_audit_log", "Can view the audit log"),
            ("impersonate_user", "Can impersonate another user"),
        ]

    def __str__(self):
        return f"{self.full_name} <{self.email}>"

    def clean(self):
        super().clean()
        if self.email:
            self.email = self.email.lower().strip()
        if self.manager_id and self.manager_id == self.pk:
            raise ValidationError({"manager": "A user cannot be their own manager."})

    @property
    def is_email_verified(self):
        return self.email_verified_at is not None

    @property
    def is_employee(self):
        return self.role == Role.EMPLOYEE

    @property
    def is_manager(self):
        return self.role == Role.MANAGER

    @property
    def is_director(self):
        return self.role == Role.DIRECTOR

    @property
    def is_administrator(self):
        """Deliberately not named is_admin — that reads as is_staff."""
        return self.role == Role.ADMIN

    @property
    def is_deactivated(self):
        return self.deactivated_at is not None

    @property
    def is_pending_invite(self):
        """Created by an administrator, password not yet set."""
        return not self.is_email_verified and not self.is_deactivated

    def reporting_chain_ids(self):
        """IDs of everyone below this user in the reporting line, at any depth.

        Walked breadth-first over `manager`, one query per level. The `seen` set
        makes it terminate even if bad data ever forms a cycle — the forms
        prevent one, but the admin and raw SQL do not.

        Memoised on this instance, because one page asks many policies about the
        same director (a task page asked 24 times). The memo is stamped with
        `org_chart_version()`, which any User save or delete bumps, so it can
        never outlive a change to the org chart made through the ORM.
        """
        memo = getattr(self, "_chain_memo", None)
        if memo is not None and memo[0] == org_chart_version():
            return set(memo[1])

        seen = set()
        frontier = {self.pk}
        while frontier:
            below = set(User.objects.filter(manager_id__in=frontier).values_list("pk", flat=True))
            frontier = below - seen - {self.pk}
            seen |= frontier
        self._chain_memo = (org_chart_version(), frozenset(seen))
        return seen

    def mark_email_verified(self):
        """Verification is what activates the account — unless an administrator
        switched it off, which an emailed link must never undo."""
        self.email_verified_at = now()
        if not self.is_deactivated:
            self.is_active = True
        self.save(update_fields=["email_verified_at", "is_active"])


class Profile(UUIDModel, TimeStampedModel):
    """Everything about a person that authentication does not need.

    Kept off User so the auth table stays narrow — it is read on every request.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    job_title = models.CharField(max_length=120, blank=True)
    bio = models.TextField(blank=True)
    avatar = models.ImageField(upload_to="avatars/", null=True, blank=True)
    working_hours_start = models.TimeField(null=True, blank=True)
    working_hours_end = models.TimeField(null=True, blank=True)
    skills = models.CharField(max_length=255, blank=True, help_text="Comma-separated.")

    def __str__(self):
        return f"Profile of {self.user.email}"

    def clean(self):
        super().clean()
        start, end = self.working_hours_start, self.working_hours_end
        if start and end and start >= end:
            raise ValidationError(
                {"working_hours_end": "End of working hours must be after the start."}
            )


class BaseToken(UUIDModel, models.Model):
    """Single-use, expiring token.

    The raw token is returned exactly once, at issue time, and never stored — the
    database holds only its SHA-256 hash. A leaked database backup therefore does
    not yield usable verification or password-reset links.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    requested_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    #: Hours until issued tokens expire. Overridden per subclass.
    lifetime_hours = 24

    class Meta:
        abstract = True
        ordering = ["-created_at"]

    def __str__(self):
        return f"{type(self).__name__} for {self.user_id} (used={self.is_used})"

    @staticmethod
    def hash_token(raw):
        return hashlib.sha256(raw.encode()).hexdigest()

    @classmethod
    def issue(cls, user, ip=None, hours=None):
        """Create a token and return (instance, raw_token).

        Any outstanding tokens of this type are invalidated first, so a fresh
        request always supersedes an old link that may have been forwarded.
        `hours` overrides the lifetime — an invitation waits longer for its
        recipient than a reset the user asked for a minute ago.
        """
        cls.revoke_all(user)

        raw = secrets.token_urlsafe(TOKEN_BYTES)
        instance = cls.objects.create(
            user=user,
            token_hash=cls.hash_token(raw),
            expires_at=now() + timedelta(hours=hours or cls.lifetime_hours),
            requested_ip=ip,
        )
        return instance, raw

    @classmethod
    def revoke_all(cls, user):
        """Burn every outstanding token — e.g. when the account is deactivated."""
        return cls.objects.filter(user=user, used_at__isnull=True).update(used_at=now())

    @classmethod
    def verify(cls, raw):
        """Return the valid token for `raw`, or None.

        Deliberately returns None for every failure mode — wrong, expired, and
        already-used tokens are indistinguishable to the caller, so the response
        cannot be used to probe which links once existed.
        """
        if not raw:
            return None
        try:
            token = cls.objects.select_related("user").get(token_hash=cls.hash_token(raw))
        except cls.DoesNotExist:
            return None
        return token if token.is_valid else None

    @property
    def is_used(self):
        return self.used_at is not None

    @property
    def is_expired(self):
        return now() >= self.expires_at

    @property
    def is_valid(self):
        return not self.is_used and not self.is_expired

    def consume(self):
        """Burn the token. Returns False if it was already spent or expired."""
        if not self.is_valid:
            return False
        self.used_at = now()
        self.save(update_fields=["used_at"])
        return True


class EmailVerificationToken(BaseToken):
    lifetime_hours = settings.EMAIL_VERIFICATION_TOKEN_HOURS

    class Meta(BaseToken.Meta):
        abstract = False
        verbose_name = "email verification token"


class PasswordResetToken(BaseToken):
    lifetime_hours = settings.PASSWORD_RESET_TOKEN_HOURS

    class Meta(BaseToken.Meta):
        abstract = False
        verbose_name = "password reset token"
