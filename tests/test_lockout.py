"""Login lockout: 5 wrong passwords in 15 minutes, per email and per IP."""

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.accounts import throttle
from apps.core.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

WRONG = "definitely-not-it-123"


def attempt(client, email, password, ip="10.0.0.1"):
    return client.post(
        reverse("accounts:login"), {"email": email, "password": password}, REMOTE_ADDR=ip
    )


def fail(client, email, times, ip="10.0.0.1"):
    for _ in range(times):
        attempt(client, email, WRONG, ip)


class TestLockout:
    def test_the_fifth_failure_locks_and_the_right_password_is_then_refused(
        self, client, employee, password, settings
    ):
        fail(client, employee.email, settings.LOGIN_FAILURE_LIMIT)

        response = attempt(client, employee.email, password)

        assert response.status_code == 429
        assert "Too many failed sign-in attempts" in response.content.decode()
        assert "_auth_user_id" not in client.session

    def test_four_failures_do_not_lock(self, client, employee, password, settings):
        fail(client, employee.email, settings.LOGIN_FAILURE_LIMIT - 1)

        response = attempt(client, employee.email, password)

        assert response.status_code == 302

    def test_success_resets_the_email_counter(self, client, employee, password, settings):
        fail(client, employee.email, settings.LOGIN_FAILURE_LIMIT - 1, ip="10.0.0.1")
        attempt(client, employee.email, password, ip="10.0.0.1")
        client.logout()

        # A new IP, because the IP counter deliberately survives a success.
        fail(client, employee.email, settings.LOGIN_FAILURE_LIMIT - 1, ip="10.0.0.2")

        assert attempt(client, employee.email, password, ip="10.0.0.2").status_code == 302

    def test_success_does_not_reset_the_ip_counter(self, client, employee, password, settings):
        """Otherwise one valid account would let an attacker refill their IP budget."""
        fail(client, "someone-else@example.com", settings.LOGIN_FAILURE_LIMIT - 1, ip="10.0.0.3")
        attempt(client, employee.email, password, ip="10.0.0.3")
        client.logout()

        attempt(client, "someone-else@example.com", WRONG, ip="10.0.0.3")

        assert throttle.is_locked("anyone@example.com", "10.0.0.3")

    def test_one_ip_spraying_many_accounts_is_stopped(self, client, employee, password, settings):
        for n in range(settings.LOGIN_FAILURE_LIMIT):
            attempt(client, f"victim{n}@example.com", WRONG, ip="203.0.113.9")

        response = attempt(client, employee.email, password, ip="203.0.113.9")

        assert response.status_code == 429

    def test_many_ips_on_one_account_are_stopped(self, client, employee, password, settings):
        for n in range(settings.LOGIN_FAILURE_LIMIT):
            attempt(client, employee.email, WRONG, ip=f"198.51.100.{n}")

        assert attempt(client, employee.email, password, ip="198.51.100.99").status_code == 429

    def test_a_forged_forwarded_for_header_does_not_dodge_the_ip_limit(self, client, settings):
        for n in range(settings.LOGIN_FAILURE_LIMIT):
            client.post(
                reverse("accounts:login"),
                {"email": f"x{n}@example.com", "password": WRONG},
                REMOTE_ADDR="203.0.113.50",
                HTTP_X_FORWARDED_FOR=f"1.2.3.{n}",
            )

        assert throttle.is_locked("fresh@example.com", "203.0.113.50")

    def test_unknown_addresses_lock_identically(self, client, settings):
        """No enumeration: a made-up address gets the same lock and message."""
        fail(client, "nobody@example.com", settings.LOGIN_FAILURE_LIMIT)

        response = attempt(client, "nobody@example.com", WRONG)

        assert response.status_code == 429
        assert "Too many failed sign-in attempts" in response.content.decode()

    def test_unverified_with_correct_password_is_not_a_failure(
        self, client, unverified_user, password, settings
    ):
        for _ in range(settings.LOGIN_FAILURE_LIMIT + 1):
            response = attempt(client, unverified_user.email, password)

        assert response.status_code == 200
        assert "not verified" in response.content.decode()

    def test_lockout_is_audited_once_without_the_address(self, client, employee, settings):
        fail(client, employee.email, settings.LOGIN_FAILURE_LIMIT + 2)

        events = AuditEvent.objects.filter(action=AuditAction.LOGIN_LOCKED)

        assert events.count() == 1
        assert employee.email not in str(events.get().metadata)
        assert events.get().metadata["email_hash"] == throttle.email_fingerprint(employee.email)


class TestUnlocking:
    def test_an_administrator_clears_the_lock_from_people(
        self, client, administrator, employee, password, settings
    ):
        fail(client, employee.email, settings.LOGIN_FAILURE_LIMIT, ip="10.9.9.9")
        client.force_login(administrator)
        page = client.get(reverse("accounts:user_edit", args=[employee.pk]))
        assert page.context["sign_in_locked"] is True

        client.post(reverse("accounts:user_unlock", args=[employee.pk]))
        client.logout()

        assert attempt(client, employee.email, password, ip="10.1.1.1").status_code == 302
        assert AuditEvent.objects.filter(action=AuditAction.LOGIN_UNLOCKED).exists()

    def test_non_administrators_cannot_unlock(self, client, manager, employee):
        client.force_login(manager)

        response = client.post(reverse("accounts:user_unlock", args=[employee.pk]))

        assert response.status_code == 403

    def test_management_command_clears_email_and_ip(self, settings):
        for _ in range(settings.LOGIN_FAILURE_LIMIT):
            throttle.record_failure("a@example.com", "10.2.2.2")

        call_command("unlock_login", "--email", "a@example.com", "--ip", "10.2.2.2", verbosity=0)

        assert not throttle.is_locked("a@example.com", "10.2.2.2")

    def test_management_command_needs_a_target(self):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError):
            call_command("unlock_login", verbosity=0)
