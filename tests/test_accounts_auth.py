"""End-to-end auth flows, driven through the views a browser would hit."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils.timezone import now

from apps.accounts.models import EmailVerificationToken, PasswordResetToken, Role, User
from tests.conftest import extract_link

pytestmark = pytest.mark.django_db

GOOD_PASSWORD = "Str0ng!Passphrase2026"


def register_payload(**overrides):
    payload = {
        "full_name": "Jordan Blake",
        "email": "jordan@example.com",
        "password1": GOOD_PASSWORD,
        "password2": GOOD_PASSWORD,
    }
    payload.update(overrides)
    return payload


class TestRegistration:
    def test_successful_registration_creates_a_pending_employee(self, client, mailbox):
        response = client.post(reverse("accounts:register"), register_payload())

        assert response.status_code == 200
        user = User.objects.get(email="jordan@example.com")
        assert user.role == Role.EMPLOYEE
        assert user.is_active is False
        assert user.email_verified_at is None
        assert len(mailbox) == 1

    def test_role_cannot_be_set_from_the_request_body(self, client, mailbox):
        """The obvious privilege-escalation attempt against open registration.

        `role` is not a form field, so a POST that includes one must be ignored
        rather than honored.
        """
        client.post(
            reverse("accounts:register"),
            register_payload(role="ADMIN", is_staff="true", is_superuser="true"),
        )

        user = User.objects.get(email="jordan@example.com")
        assert user.role == Role.EMPLOYEE
        assert user.is_staff is False
        assert user.is_superuser is False

    def test_mismatched_passwords_are_rejected(self, client):
        response = client.post(
            reverse("accounts:register"),
            register_payload(password2="something-else-entirely"),
        )

        assert response.status_code == 200
        assert not User.objects.filter(email="jordan@example.com").exists()

    @pytest.mark.parametrize("weak", ["short1!A", "password1234", "123456789012"])
    def test_weak_passwords_are_rejected(self, client, weak):
        client.post(
            reverse("accounts:register"),
            register_payload(password1=weak, password2=weak),
        )

        assert not User.objects.filter(email="jordan@example.com").exists()

    def test_duplicate_email_is_rejected_case_insensitively(self, client, employee):
        client.post(
            reverse("accounts:register"),
            register_payload(email=employee.email.upper()),
        )

        assert User.objects.filter(email__iexact=employee.email).count() == 1

    def test_verification_email_contains_a_working_link(self, client, mailbox):
        client.post(reverse("accounts:register"), register_payload())

        link = extract_link(mailbox[0], "/accounts/verify/")
        assert link.startswith("http")


class TestEmailVerification:
    def test_clicking_the_link_activates_and_signs_in(self, client, mailbox):
        client.post(reverse("accounts:register"), register_payload())
        link = extract_link(mailbox[0], "/accounts/verify/")

        response = client.get(link, follow=True)

        user = User.objects.get(email="jordan@example.com")
        assert user.is_active is True
        assert user.is_email_verified is True
        assert response.wsgi_request.user.is_authenticated

    def test_the_link_works_only_once(self, client, mailbox):
        client.post(reverse("accounts:register"), register_payload())
        link = extract_link(mailbox[0], "/accounts/verify/")
        client.get(link)
        client.post(reverse("accounts:logout"))

        response = client.get(link)

        assert response.status_code == 400

    def test_an_expired_link_is_refused(self, client, unverified_user):
        token, raw = EmailVerificationToken.issue(unverified_user)
        token.expires_at = now() - timedelta(seconds=1)
        token.save(update_fields=["expires_at"])

        response = client.get(reverse("accounts:verify_email", args=[raw]))

        assert response.status_code == 400
        unverified_user.refresh_from_db()
        assert unverified_user.is_active is False

    def test_a_forged_token_is_refused(self, client):
        response = client.get(reverse("accounts:verify_email", args=["totally-made-up"]))

        assert response.status_code == 400

    def test_resend_issues_a_new_link_and_kills_the_old_one(self, client, unverified_user, mailbox):
        _first, first_raw = EmailVerificationToken.issue(unverified_user)

        client.post(
            reverse("accounts:resend_verification"),
            {"email": unverified_user.email},
        )

        assert len(mailbox) == 1
        assert client.get(reverse("accounts:verify_email", args=[first_raw])).status_code == 400

    def test_resend_does_not_reveal_whether_an_account_exists(self, client, mailbox):
        """Same page, same status, for a stranger's address."""
        known = client.post(
            reverse("accounts:resend_verification"), {"email": "nobody@example.com"}
        )

        assert known.status_code == 200
        assert len(mailbox) == 0


class TestLogin:
    def test_verified_user_can_sign_in(self, client, employee, password):
        response = client.post(
            reverse("accounts:login"),
            {"email": employee.email, "password": password},
            follow=True,
        )

        assert response.wsgi_request.user.is_authenticated

    def test_email_is_case_insensitive_at_login(self, client, employee, password):
        response = client.post(
            reverse("accounts:login"),
            {"email": employee.email.upper(), "password": password},
            follow=True,
        )

        assert response.wsgi_request.user.is_authenticated

    def test_unverified_user_cannot_sign_in(self, client, unverified_user, password):
        """The headline rule: an account is not usable until the link is clicked."""
        response = client.post(
            reverse("accounts:login"),
            {"email": unverified_user.email, "password": password},
        )

        assert not response.wsgi_request.user.is_authenticated

    def test_unverified_user_is_told_to_verify_rather_than_that_login_failed(
        self, client, unverified_user, password
    ):
        response = client.post(
            reverse("accounts:login"),
            {"email": unverified_user.email, "password": password},
        )

        assert "not verified" in response.content.decode()
        assert response.context["show_resend"] is True

    def test_a_wrong_password_never_reveals_verification_state(self, client, unverified_user):
        """Otherwise this endpoint tells strangers which addresses have accounts."""
        response = client.post(
            reverse("accounts:login"),
            {"email": unverified_user.email, "password": "not-the-right-password"},
        )

        body = response.content.decode()
        assert "not verified" not in body
        assert "Incorrect email or password" in body

    def test_unknown_email_gets_the_generic_error(self, client):
        response = client.post(
            reverse("accounts:login"),
            {"email": "ghost@example.com", "password": "whatever-it-is-1234"},
        )

        assert "Incorrect email or password" in response.content.decode()

    def test_login_records_the_client_ip(self, client, employee, password):
        client.post(
            reverse("accounts:login"),
            {"email": employee.email, "password": password},
        )

        employee.refresh_from_db()
        assert employee.last_login_ip is not None

    def test_logout_requires_post(self, client, employee):
        """A GET logout can be fired by any <img> tag on any page."""
        client.force_login(employee)

        assert client.get(reverse("accounts:logout")).status_code == 405

    def test_logout_ends_the_session(self, client, employee):
        client.force_login(employee)

        response = client.post(reverse("accounts:logout"), follow=True)

        assert not response.wsgi_request.user.is_authenticated


class TestPasswordReset:
    def test_full_reset_flow(self, client, employee, mailbox):
        client.post(reverse("accounts:password_reset"), {"email": employee.email})
        link = extract_link(mailbox[0], "/accounts/password-reset/")

        new_password = "Rotated!Passphrase2026"
        client.post(link, {"new_password1": new_password, "new_password2": new_password})

        employee.refresh_from_db()
        assert employee.check_password(new_password)

    def test_reset_link_is_single_use(self, client, employee, mailbox):
        client.post(reverse("accounts:password_reset"), {"email": employee.email})
        link = extract_link(mailbox[0], "/accounts/password-reset/")
        first = "Rotated!Passphrase2026"
        client.post(link, {"new_password1": first, "new_password2": first})

        second = "Another!Passphrase2026"
        response = client.post(link, {"new_password1": second, "new_password2": second})

        assert response.status_code == 400
        employee.refresh_from_db()
        assert employee.check_password(first)

    def test_expired_reset_link_is_refused(self, client, employee):
        token, raw = PasswordResetToken.issue(employee)
        token.expires_at = now() - timedelta(seconds=1)
        token.save(update_fields=["expires_at"])

        response = client.get(reverse("accounts:password_reset_confirm", args=[raw]))

        assert response.status_code == 400

    def test_unknown_address_gets_an_identical_response(self, client, employee, mailbox):
        """Otherwise the reset form is an account-existence oracle."""
        real = client.post(reverse("accounts:password_reset"), {"email": employee.email})
        fake = client.post(reverse("accounts:password_reset"), {"email": "ghost@example.com"})

        assert real.status_code == fake.status_code
        assert len(mailbox) == 1  # only the real address was mailed

    def test_reset_also_verifies_an_unverified_account(self, client, unverified_user, mailbox):
        """A reset proves mailbox control, which is what verification proves."""
        client.post(reverse("accounts:password_reset"), {"email": unverified_user.email})
        link = extract_link(mailbox[0], "/accounts/password-reset/")

        new_password = "Recovered!Passphrase26"
        client.post(link, {"new_password1": new_password, "new_password2": new_password})

        unverified_user.refresh_from_db()
        assert unverified_user.is_email_verified is True
        assert unverified_user.is_active is True

    def test_weak_new_password_is_rejected(self, client, employee, mailbox, password):
        client.post(reverse("accounts:password_reset"), {"email": employee.email})
        link = extract_link(mailbox[0], "/accounts/password-reset/")

        client.post(link, {"new_password1": "password123", "new_password2": "password123"})

        employee.refresh_from_db()
        assert employee.check_password(password)


class TestAccessControl:
    def test_dashboard_requires_login(self, client):
        response = client.get(reverse("dashboard:home"))

        assert response.status_code == 302
        assert reverse("accounts:login") in response.url

    def test_authenticated_user_reaches_the_dashboard(self, client, employee):
        client.force_login(employee)

        assert client.get(reverse("dashboard:home")).status_code == 200

    def test_new_employee_sees_an_explained_empty_state(self, client, employee):
        """A blank first screen reads as a broken app (architecture.md §6.1)."""
        client.force_login(employee)

        body = client.get(reverse("dashboard:home")).content.decode()

        assert "You're all set up" in body
        assert "assigns them to you" in body

    def test_signed_in_user_is_bounced_away_from_register_and_login(self, client, employee):
        client.force_login(employee)

        assert client.get(reverse("accounts:register")).status_code == 302
        assert client.get(reverse("accounts:login")).status_code == 302
