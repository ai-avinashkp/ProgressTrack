"""User model, manager, and single-use token behaviour."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils.timezone import now

from apps.accounts.models import EmailVerificationToken, PasswordResetToken, Profile, Role, User

pytestmark = pytest.mark.django_db


class TestUserManager:
    def test_create_user_is_inactive_and_unverified(self):
        """Registration must not produce a usable account on its own."""
        user = User.objects.create_user(
            email="new@example.com", password="Passw0rd!2026x", full_name="Casey Fox"
        )

        assert user.is_active is False
        assert user.email_verified_at is None
        assert user.role == Role.EMPLOYEE

    def test_create_user_lowercases_the_whole_address(self):
        """normalize_email only lowercases the domain, which is not enough.

        Without this, Alice@Example.com and alice@example.com are two accounts.
        """
        user = User.objects.create_user(
            email="Alice@Example.COM", password="Passw0rd!2026x", full_name="Casey Fox"
        )

        assert user.email == "alice@example.com"

    def test_duplicate_email_is_rejected_regardless_of_case(self):
        User.objects.create_user(
            email="dup@example.com", password="Passw0rd!2026x", full_name="Casey Fox"
        )

        with pytest.raises(ValidationError):
            User.objects.create_user(
                email="DUP@example.com", password="Passw0rd!2026x", full_name="Casey Fox"
            )

    def test_create_user_requires_an_email(self):
        with pytest.raises(ValueError, match="email address is required"):
            User.objects.create_user(email="", password="Passw0rd!2026x", full_name="Casey Fox")

    def test_create_superuser_is_usable_immediately(self):
        """A console-created superuser cannot click a link in a terminal."""
        user = User.objects.create_superuser(
            email="root@example.com", password="Passw0rd!2026x", full_name="Casey Fox"
        )

        assert user.is_active is True
        assert user.is_staff is True
        assert user.is_superuser is True
        assert user.role == Role.ADMIN
        assert user.is_email_verified is True

    def test_password_is_hashed(self):
        user = User.objects.create_user(
            email="h@example.com", password="Passw0rd!2026x", full_name="Casey Fox"
        )

        assert user.password != "Passw0rd!2026x"
        assert user.check_password("Passw0rd!2026x")


class TestUserModel:
    def test_role_helpers(self, employee, manager, administrator):
        assert employee.is_employee and not employee.is_manager
        assert manager.is_manager and not manager.is_administrator
        assert administrator.is_administrator

    def test_mark_email_verified_activates_the_account(self, unverified_user):
        assert unverified_user.is_active is False

        unverified_user.mark_email_verified()
        unverified_user.refresh_from_db()

        assert unverified_user.is_active is True
        assert unverified_user.is_email_verified is True

    def test_a_user_cannot_be_their_own_manager(self, employee):
        employee.manager = employee

        with pytest.raises(ValidationError, match="own manager"):
            employee.full_clean()

    def test_unknown_timezone_is_rejected(self, employee):
        """Employees are remote; a bad zone would silently break every rendered time."""
        employee.timezone = "Mars/Olympus_Mons"

        with pytest.raises(ValidationError):
            employee.full_clean()

    def test_profile_is_created_automatically(self, employee):
        assert Profile.objects.filter(user=employee).exists()


class TestTokens:
    def test_raw_token_is_never_stored(self, employee):
        """A leaked database dump must not yield working links."""
        token, raw = EmailVerificationToken.issue(employee)

        assert raw not in token.token_hash
        assert token.token_hash == EmailVerificationToken.hash_token(raw)
        assert len(token.token_hash) == 64

    def test_verify_returns_the_token_for_a_good_value(self, employee):
        _token, raw = EmailVerificationToken.issue(employee)

        assert EmailVerificationToken.verify(raw) is not None

    @pytest.mark.parametrize("bad", ["", None, "not-a-real-token"])
    def test_verify_rejects_junk(self, employee, bad):
        EmailVerificationToken.issue(employee)

        assert EmailVerificationToken.verify(bad) is None

    def test_token_is_single_use(self, employee):
        _token, raw = EmailVerificationToken.issue(employee)

        assert EmailVerificationToken.verify(raw).consume() is True
        # Second attempt must fail, not silently succeed.
        assert EmailVerificationToken.verify(raw) is None

    def test_expired_token_is_invalid(self, employee):
        token, raw = EmailVerificationToken.issue(employee)
        token.expires_at = now() - timedelta(seconds=1)
        token.save(update_fields=["expires_at"])

        assert EmailVerificationToken.verify(raw) is None

    def test_consume_refuses_an_expired_token(self, employee):
        token, _raw = EmailVerificationToken.issue(employee)
        token.expires_at = now() - timedelta(seconds=1)
        token.save(update_fields=["expires_at"])

        assert token.consume() is False

    def test_issuing_invalidates_the_previous_token(self, employee):
        """A forwarded or leaked older link must stop working once a new one is asked for."""
        _first, first_raw = EmailVerificationToken.issue(employee)
        _second, second_raw = EmailVerificationToken.issue(employee)

        assert EmailVerificationToken.verify(first_raw) is None
        assert EmailVerificationToken.verify(second_raw) is not None

    def test_lifetimes_come_from_settings(self, settings):
        assert EmailVerificationToken.lifetime_hours == settings.EMAIL_VERIFICATION_TOKEN_HOURS
        assert PasswordResetToken.lifetime_hours == settings.PASSWORD_RESET_TOKEN_HOURS

    def test_token_types_are_not_interchangeable(self, employee):
        """A verification link must not double as a password reset link."""
        _token, raw = EmailVerificationToken.issue(employee)

        assert PasswordResetToken.verify(raw) is None
