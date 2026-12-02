"""Phase 8 step 5: rate limits, and the site surviving Redis being down or full.

"Redis down" is simulated with a cache backend that raises on every call
(tests/broken_cache.py), plus a broker that refuses jobs.
"""

import asyncio
import logging
import re

import pytest
from asgiref.sync import async_to_sync
from django.contrib.sessions.backends.cached_db import SessionStore as StockCachedDB
from django.core import mail
from django.urls import reverse
from kombu.exceptions import OperationalError

from apps.accounts.models import User
from apps.core import ratelimit, safecache
from apps.core.queue import enqueue
from apps.core.safecache import FailSoftCache
from apps.core.tasks import send_email
from apps.tasks.models import TaskStatus, UpdateStatus
from tests.factories import (
    CONFIRM,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db

#: Each response carries a fresh CSRF token; strip it before comparing pages.
CSRF = re.compile(r'"X-CSRFToken": "[^"]+"|name="csrfmiddlewaretoken" value="[^"]+"')

BROKEN = {"default": {"BACKEND": "tests.broken_cache.BrokenCache"}}
FULL = {"default": {"BACKEND": "tests.broken_cache.FullCache"}}


@pytest.fixture
def redis_down(settings):
    """The cache raises on every call, and sessions use the production engine."""
    settings.CACHES = BROKEN
    settings.SESSION_ENGINE = "apps.core.sessions"
    yield
    safecache._last_logged.clear()


@pytest.fixture
def broker_down(monkeypatch):
    """Every job's .delay() fails the way kombu does when Redis refuses the connection.

    Patched per task object rather than on the Task class: an instance attribute
    left by another test's monkeypatch would otherwise shadow a class-level patch."""
    from apps.notifications.tasks import notify_assignee, notify_author, notify_reviewers
    from apps.tasks.tasks import process_screenshot

    def refuse(*args, **kwargs):
        raise OperationalError("Error 111 connecting to 127.0.0.1:6379. Connection refused.")

    for task in (send_email, notify_reviewers, notify_author, notify_assignee, process_screenshot):
        monkeypatch.setattr(task, "delay", refuse)


def register(client, email="new.person@example.com", ip="198.51.100.7"):
    return client.post(
        reverse("accounts:register"),
        {
            "email": email,
            "full_name": "New Person",
            "password1": "A-long-Passw0rd!2026",
            "password2": "A-long-Passw0rd!2026",
        },
        REMOTE_ADDR=ip,
    )


def login(client, user, password, ip="198.51.100.7"):
    return client.post(
        reverse("accounts:login"), {"email": user.email, "password": password}, REMOTE_ADDR=ip
    )


# ---------------------------------------------------------------------------
# The building blocks
# ---------------------------------------------------------------------------


class TestFailSoftCache:
    @pytest.fixture
    def soft(self, settings):
        settings.CACHES = BROKEN
        from django.core.cache import caches

        yield FailSoftCache(caches["default"])
        safecache._last_logged.clear()

    def test_reads_are_misses(self, soft):
        assert soft.get("k") is None
        assert soft.get("k", "fallback") == "fallback"
        assert soft.has_key("k") is False
        assert ("k" in soft) is False

    def test_writes_are_skipped(self, soft):
        soft.set("k", 1)
        assert soft.add("k", 1) is None  # neither "added" nor "already there"
        assert soft.incr("k") is None
        assert soft.delete("k") is False

    def test_async_too(self, soft):
        async def go():
            await soft.aset("k", 1)
            return await soft.aget("k", "d"), await soft.ahas_key("k"), await soft.adelete("k")

        assert async_to_sync(go)() == ("d", False, False)

    def test_a_missing_counter_still_raises_valueerror(self):
        soft = FailSoftCache(safecache.default_cache)
        with pytest.raises(ValueError):
            soft.incr("never-set")

    def test_logged_but_not_flooded(self, soft, caplog):
        with caplog.at_level(logging.WARNING, logger="security"):
            for _ in range(50):
                soft.get("k")
        assert len([r for r in caplog.records if "Cache get failed" in r.message]) == 1

    def test_other_attributes_pass_through(self, soft):
        assert soft.default_timeout == 300


class TestRateLimit:
    def test_counts_to_the_limit(self):
        assert [ratelimit.allow("t:k", 3, 60) for _ in range(5)] == [True, True, True, False, False]
        assert ratelimit.count("t:k") == 5
        ratelimit.clear("t:k")
        assert ratelimit.count("t:k") == 0

    def test_fails_open_when_redis_is_down(self, redis_down):
        assert all(ratelimit.allow("t:k", 1, 60) for _ in range(10))
        assert ratelimit.count("t:k") == 0

    def test_fails_open_when_redis_is_full(self, settings):
        settings.CACHES = FULL
        assert all(ratelimit.allow("t:k", 1, 60) for _ in range(10))


class TestEnqueue:
    def test_normally_queued(self, mailbox):
        result = enqueue(send_email, "Hi", "Body", "a@example.com")
        assert result.successful()
        assert len(mailbox) == 1

    def test_runs_inline_when_the_broker_is_down(self, broker_down, mailbox, caplog):
        with caplog.at_level(logging.WARNING, logger="apps.core.queue"):
            result = enqueue(send_email, "Hi", "Body", "a@example.com")
        assert result.successful()
        assert len(mailbox) == 1
        assert "running apps.core.tasks.send_email inline" in caplog.text

    def test_an_inline_failure_never_reaches_the_caller(self, broker_down, monkeypatch):
        def explode(**kwargs):
            raise RuntimeError("smtp on fire")

        monkeypatch.setattr("apps.core.tasks.send_mail", explode)
        result = enqueue(send_email, "Hi", "Body", "a@example.com")
        assert result.failed()


# ---------------------------------------------------------------------------
# The whole site with Redis down
# ---------------------------------------------------------------------------


class TestRedisDown:
    def test_stock_cached_db_would_500_on_sign_in(self, settings):
        """Why apps/core/sessions.py exists: Django's own engine raises here."""
        settings.CACHES = BROKEN
        import redis

        with pytest.raises(redis.ConnectionError):
            StockCachedDB().create()

    def test_sign_in_still_works(self, client, redis_down, password):
        user = UserFactory()

        assert login(client, user, password).status_code == 302
        assert client.get(reverse("dashboard:home")).context["user"] == user

        client.post(reverse("accounts:logout"))
        assert client.get(reverse("dashboard:home")).status_code == 302

    def test_registration_still_sends_the_email(self, client, redis_down, broker_down, mailbox):
        response = register(client)

        assert response.status_code == 200
        assert User.objects.filter(email="new.person@example.com").exists()
        assert len(mailbox) == 1
        assert "/accounts/verify/" in mailbox[0].body

    def test_password_reset_still_sends(self, client, redis_down, broker_down, mailbox):
        user = UserFactory()
        client.post(reverse("accounts:password_reset"), {"email": user.email})
        assert len(mailbox) == 1

    def test_an_update_can_still_be_submitted(self, client, redis_down, broker_down):
        employee = UserFactory()
        task = TaskFactory(
            project=ProjectFactory(owner=ManagerFactory()), status=TaskStatus.IN_PROGRESS
        )
        assign_to_task(employee, task)
        draft = TaskUpdateFactory(
            task=task, author=employee, status=UpdateStatus.DRAFT, progress_percent=30
        )
        client.force_login(employee)

        response = client.post(
            reverse("tasks:update_edit", args=[draft.pk]),
            {
                "intent": "submit",
                "body_md": "Did the work.",
                "blockers_md": "",
                "hours_spent": "2",
                "progress_percent": 40,
                "regression_reason": "",
                **CONFIRM,
            },
        )

        assert response.status_code == 302
        draft.refresh_from_db()
        assert draft.status == UpdateStatus.SUBMITTED

    def test_admins_see_it_on_the_health_card(self, client, redis_down):
        from tests.factories import AdminFactory

        client.force_login(AdminFactory())
        health = client.get(reverse("dashboard:home")).context["health"]
        redis_row = next(c for c in health if c["name"] == "Redis cache")
        assert redis_row["ok"] is False

    def test_email_dedupe_without_a_cache_still_sends(self, redis_down, mailbox):
        assert send_email.delay("Hi", "Body", "a@example.com").get() is True
        assert len(mailbox) == 1


# ---------------------------------------------------------------------------
# The new limits
# ---------------------------------------------------------------------------


class TestRegistrationLimit:
    def test_per_ip(self, client, settings):
        settings.REGISTRATIONS_PER_IP_PER_HOUR = 2
        for n in range(2):
            assert register(client, email=f"p{n}@example.com").status_code == 200

        response = register(client, email="p3@example.com")

        assert response.status_code == 429
        assert "Too many new accounts" in response.text
        assert not User.objects.filter(email="p3@example.com").exists()
        assert register(client, email="p4@example.com", ip="203.0.113.9").status_code == 200

    def test_invalid_forms_do_not_count(self, client, settings):
        settings.REGISTRATIONS_PER_IP_PER_HOUR = 1
        client.post(reverse("accounts:register"), {"email": "bad"}, REMOTE_ADDR="198.51.100.7")
        assert register(client).status_code == 200


class TestAccountEmailLimit:
    def reset(self, client, email, ip="198.51.100.7"):
        return client.post(reverse("accounts:password_reset"), {"email": email}, REMOTE_ADDR=ip)

    def test_per_address(self, client, settings, mailbox):
        settings.ACCOUNT_EMAILS_PER_ADDRESS_PER_HOUR = 2
        user = UserFactory()
        pages = [
            CSRF.sub("", self.reset(client, user.email, ip=f"10.0.0.{n}").text) for n in range(4)
        ]

        assert len(mailbox) == 2
        assert len(set(pages)) == 1  # the visitor can't tell the difference

    def test_per_ip_across_addresses(self, client, settings, mailbox):
        settings.ACCOUNT_EMAILS_PER_IP_PER_HOUR = 3
        users = UserFactory.create_batch(5)
        for user in users:
            self.reset(client, user.email)
        assert len(mailbox) == 3

    def test_unknown_addresses_count_too(self, client, settings, mailbox):
        """Otherwise the limit itself would reveal which addresses exist."""
        settings.ACCOUNT_EMAILS_PER_IP_PER_HOUR = 2
        self.reset(client, "nobody1@example.com")
        self.reset(client, "nobody2@example.com")
        self.reset(client, UserFactory().email)
        assert mailbox == []

    def test_verification_resend_shares_the_budget(self, client, settings, unverified_user):
        settings.ACCOUNT_EMAILS_PER_ADDRESS_PER_HOUR = 1
        mail.outbox = []
        for _ in range(3):
            client.post(reverse("accounts:resend_verification"), {"email": unverified_user.email})
        assert len(mail.outbox) == 1


def test_the_safe_cache_is_what_jobs_use():
    from apps.core import tasks as core_tasks
    from apps.notifications import tasks as notification_tasks

    assert core_tasks.cache is safecache.cache
    assert notification_tasks.cache is safecache.cache
    assert asyncio.iscoroutinefunction(FailSoftCache.aget)
