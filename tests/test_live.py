"""Phase 8 step 4: live delivery over SSE.

The stream is a plain ASGI app (see apps/notifications/stream.py), so it is
driven the way uvicorn drives it: a scope, receive() and send(). A test reads a
few body pieces and then the "browser" disconnects.
"""

import asyncio
import json
from functools import partial

import pytest
import redis
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.test import Client
from django.urls import reverse

from apps.notifications import live, stream
from apps.notifications.live import Hub, event_id_for, hub, publish
from apps.notifications.models import Notification, Verb
from apps.notifications.services import notify, queue_changed, queue_watchers
from apps.notifications.stream import EVENTS_PATH, event_stream
from apps.reviews.models import ReviewDecision
from apps.reviews.services import decide
from apps.tasks.models import TaskStatus, UpdateStatus
from apps.tasks.updates import submit
from tests.factories import (
    AdminFactory,
    DirectorFactory,
    ManagerFactory,
    ProjectFactory,
    TaskFactory,
    TaskUpdateFactory,
    UserFactory,
    assign_to_task,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def org():
    director = DirectorFactory()
    manager = ManagerFactory(manager=director)
    employee = UserFactory(manager=manager)
    task = TaskFactory(project=ProjectFactory(owner=manager), status=TaskStatus.IN_PROGRESS)
    assign_to_task(employee, task)
    return {"director": director, "manager": manager, "employee": employee, "task": task}


class FakeRedis:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def publish(self, channel, message):
        if self.fail:
            raise redis.ConnectionError("down")
        self.sent.append((channel, json.loads(message)))


@pytest.fixture
def wire(settings, monkeypatch):
    """Live events on, Redis replaced by a recorder."""
    settings.LIVE_EVENTS_ENABLED = True
    fake = FakeRedis()
    monkeypatch.setattr(live, "_redis", lambda: fake)
    return fake


def make(recipient, task, **kwargs):
    return notify(
        recipient,
        Verb.TASK_ASSIGNED,
        task,
        message=f"You were given “{task.title}”",
        link=reverse("tasks:detail", args=[task.pk]),
        **kwargs,
    )


class TestPublish:
    def test_off_means_nothing_sent(self, org):
        assert publish([org["employee"].pk], "queue") == 0

    def test_addressed_per_user(self, wire, org):
        publish([org["employee"].pk, org["employee"].pk, org["manager"].pk], "queue")
        channels = sorted(c for c, _ in wire.sent)
        assert channels == sorted(f"pt:user:{u.pk}" for u in (org["employee"], org["manager"]))

    def test_redis_down_never_breaks_the_action(self, settings, monkeypatch, org):
        settings.LIVE_EVENTS_ENABLED = True
        monkeypatch.setattr(live, "_redis", lambda: FakeRedis(fail=True))
        assert publish([org["employee"].pk], "queue") == 0

    def test_a_notification_is_pushed_after_it_is_written(
        self, wire, org, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=False) as pending:
            n = make(org["employee"], org["task"])
        assert wire.sent == []  # nothing before commit
        for callback in pending:
            callback()

        channel, message = wire.sent[0]
        assert channel == f"pt:user:{org['employee'].pk}"
        assert message["event"] == "notification"
        assert message["id"] == event_id_for(n)
        assert message["data"] == {"message": n.message, "link": n.link, "unread": 1}


class TestQueueEvents:
    def test_watchers_are_those_who_manage_the_project(self, org):
        admin = AdminFactory()
        ManagerFactory()  # a stranger
        watchers = set(queue_watchers(org["task"].project))
        assert watchers == {org["manager"], org["director"], admin}

    def test_submitting_tells_the_watchers_but_not_the_author(
        self, wire, org, django_capture_on_commit_callbacks
    ):
        update = TaskUpdateFactory(
            task=org["task"], author=org["employee"], status=UpdateStatus.DRAFT
        )
        with django_capture_on_commit_callbacks(execute=True):
            submit(update, actor=org["employee"])

        queue_to = {c for c, m in wire.sent if m["event"] == "queue"}
        assert queue_to == {f"pt:user:{org['manager'].pk}", f"pt:user:{org['director'].pk}"}
        assert all(m["data"] == {} for _, m in wire.sent if m["event"] == "queue")

    def test_a_managers_own_update_is_not_announced_to_them(self, wire, org):
        update = TaskUpdateFactory(task=org["task"], author=org["manager"])
        queue_changed(update)
        assert {c for c, _ in wire.sent} == {f"pt:user:{org['director'].pk}"}

    def test_deciding_refreshes_the_queue(self, wire, org, django_capture_on_commit_callbacks):
        update = TaskUpdateFactory(task=org["task"], author=org["employee"])
        with django_capture_on_commit_callbacks(execute=True):
            decide(update, org["manager"], ReviewDecision.APPROVED)
        assert any(m["event"] == "queue" for _, m in wire.sent)


class TestHub:
    def test_only_the_addressee_receives(self):
        h = Hub()
        mine, theirs = h.subscribe("a"), h.subscribe("b")
        h.dispatch("a", {"event": "queue"})
        assert mine.queue.qsize() == 1
        assert theirs.queue.qsize() == 0

    def test_a_slow_stream_is_marked_to_close(self, monkeypatch):
        monkeypatch.setattr(live, "QUEUE_SIZE", 2)
        h = Hub()
        sub = h.subscribe("a")
        for _ in range(3):
            h.dispatch("a", {"event": "queue"})
        assert sub.overflowed

    def test_the_reader_fans_one_subscription_out_and_survives_a_drop(self, settings, monkeypatch):
        """The process's single Redis subscription: junk is ignored, a message
        reaches the addressee, and a lost connection is re-established."""
        settings.LIVE_EVENTS_ENABLED = True
        connects = []

        class FakePubSub:
            def __init__(self, attempt):
                self.attempt = attempt

            async def psubscribe(self, pattern):
                assert pattern == live.PATTERN

            async def listen(self):
                if self.attempt == 0:
                    raise redis.ConnectionError("dropped")
                yield {"type": "psubscribe", "channel": b"pt:user:*", "data": 1}
                yield {"type": "pmessage", "channel": b"pt:user:a", "data": b"not json"}
                yield {
                    "type": "pmessage",
                    "channel": b"pt:user:a",
                    "data": json.dumps({"event": "queue", "data": {}, "id": None}),
                }
                await asyncio.Event().wait()  # then idle, like a real subscription

        class FakeClient:
            def __init__(self):
                self.attempt = len(connects)
                connects.append(self)

            def pubsub(self):
                return FakePubSub(self.attempt)

            async def aclose(self):
                pass

        monkeypatch.setattr(live.aioredis.Redis, "from_url", lambda url: FakeClient())
        monkeypatch.setattr(live.asyncio, "sleep", partial(asyncio.sleep, 0))  # no backoff wait

        async def go():
            h = Hub()
            sub = h.subscribe("a")
            message = await asyncio.wait_for(sub.queue.get(), 2)
            h._reader.cancel()
            await asyncio.gather(h._reader, return_exceptions=True)
            return message, sub.queue.qsize()

        message, left = async_to_sync(go)()
        assert message == {"event": "queue", "data": {}, "id": None}
        assert left == 0  # the junk message was dropped, not delivered
        assert len(connects) == 2  # the drop was followed by a reconnect

    def test_unsubscribe_forgets_the_stream(self):
        h = Hub()
        sub = h.subscribe("a")
        h.unsubscribe("a", sub)
        h.unsubscribe("a", sub)  # twice is fine
        assert h.connections == 0


def session_cookie(user):
    """A real session for `user`, made the way signing in makes one."""
    browser = Client()
    browser.force_login(user)
    return f"{settings.SESSION_COOKIE_NAME}={browser.cookies[settings.SESSION_COOKIE_NAME].value}"


def read_stream(user, chunks, headers=None, during=None, method="GET", host="testserver"):
    """Run the ASGI app as uvicorn would: read `chunks` body pieces, then the
    browser goes away (http.disconnect). `during(user)` runs after the first two
    pieces (retry + hello), to dispatch something mid-stream.

    Returns (status, response headers, body pieces)."""
    raw = [(b"host", host.encode())]
    if user is not None:
        raw.append((b"cookie", session_cookie(user).encode()))
    for name, value in (headers or {}).items():
        raw.append((name.lower().encode(), value.encode()))
    scope = {"type": "http", "method": method, "path": EVENTS_PATH, "headers": raw}

    async def go():
        gone = asyncio.Event()
        start, pieces = {}, []

        async def receive():
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                start.update(message)
                return
            if message.get("body"):
                pieces.append(message["body"].decode())
                if len(pieces) == 2 and during is not None:
                    during(user)
            if len(pieces) >= chunks:
                gone.set()

        await asyncio.wait_for(event_stream(scope, receive, send), 5)
        return start.get("status"), dict(start.get("headers", [])), pieces

    return async_to_sync(go)()


def parse(chunk):
    fields = {}
    for line in chunk.strip().splitlines():
        key, _, value = line.partition(": ")
        fields[key] = value
    if "data" in fields:
        fields["data"] = json.loads(fields["data"])
    return fields


def test_production_never_gives_a_stream_its_own_thread():
    assert stream.run_sync.keywords == {"thread_sensitive": False}


class TestStream:
    @pytest.fixture(autouse=True)
    def _same_thread(self, monkeypatch):
        """In production sync work runs on the shared pool (see the test below).
        The test database lives in this thread's open transaction, so here it
        runs on this thread instead."""
        monkeypatch.setattr(stream, "run_sync", partial(sync_to_async, thread_sensitive=True))

    def test_asgi_routes_events_around_django(self):
        from config import asgi

        assert asgi.application is not asgi.django_application
        assert reverse("events") == EVENTS_PATH

    def test_signed_out_is_refused(self):
        status, _, _ = read_stream(None, 1)
        assert status == 403

    def test_a_stale_session_is_refused(self, org):
        org["employee"].is_active = False
        org["employee"].save()
        status, _, _ = read_stream(org["employee"], 1)
        assert status == 403

    def test_a_forged_cookie_is_refused(self):
        status, _, _ = read_stream(None, 1, headers={"cookie": "sessionid=not-a-real-session"})
        assert status == 403

    def test_unknown_host_is_refused(self, org):
        status, _, _ = read_stream(org["employee"], 1, host="evil.example")
        assert status == 400

    def test_only_get(self, org):
        status, _, _ = read_stream(org["employee"], 1, method="POST")
        assert status == 405

    def test_under_wsgi_the_page_polls_instead(self, client, org):
        client.force_login(org["employee"])
        assert client.get(reverse("events")).status_code == 204

    def test_hello_carries_the_unread_count(self, org):
        n = make(org["employee"], org["task"])
        status, headers, chunks = read_stream(org["employee"], 2)

        assert status == 200
        assert headers[b"content-type"].startswith(b"text/event-stream")
        assert headers[b"cache-control"].startswith(b"no-cache")
        assert chunks[0] == "retry: 5000\n\n"
        hello = parse(chunks[1])
        assert hello["event"] == "hello"
        assert hello["data"] == {"unread": 1}
        assert hello["id"] == event_id_for(n)

    def test_reconnect_catches_up_from_last_event_id(self, org):
        first = make(org["employee"], org["task"])
        second = make(org["employee"], TaskFactory())
        third = make(org["employee"], TaskFactory())
        Notification.objects.filter(pk=second.pk).update(created_at=first.created_at)
        Notification.objects.filter(pk=third.pk).update(
            created_at=first.created_at.replace(microsecond=0).replace(year=2030)
        )

        _, _, chunks = read_stream(
            org["employee"], 3, headers={"Last-Event-ID": event_id_for(first)}
        )

        replayed = parse(chunks[2])
        assert replayed["event"] == "notification"
        assert replayed["data"]["link"] == third.link

    def test_live_events_arrive_and_duplicates_are_dropped(self, org):
        def during(user):
            hub.dispatch(user.pk, {"event": "notification", "id": "1", "data": {"x": 1}})
            hub.dispatch(user.pk, {"event": "queue", "id": None, "data": {}})

        make(org["employee"], org["task"])  # hello's id is now far above "1"
        _, _, chunks = read_stream(org["employee"], 3, during=during)

        assert parse(chunks[2])["event"] == "queue"

    def test_heartbeat(self, org, monkeypatch):
        monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 0.01)
        _, _, chunks = read_stream(org["employee"], 3)
        assert chunks[2] == ": ping\n\n"

    def test_streams_end_for_reauthentication(self, org, settings):
        settings.LIVE_MAX_STREAM_SECONDS = 0
        _, _, chunks = read_stream(org["employee"], 10)
        assert len(chunks) == 2  # retry + hello, then closed
        assert hub.connections == 0

    def test_a_browser_leaving_ends_the_stream_at_once(self, org, monkeypatch):
        monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 3600)  # no ping to notice it by
        _, _, chunks = read_stream(org["employee"], 2)
        assert len(chunks) == 2
        assert hub.connections == 0

    def test_nothing_from_someone_elses_channel(self, org):
        def during(user):
            hub.dispatch(org["manager"].pk, {"event": "queue", "id": None, "data": {}})
            hub.dispatch(user.pk, {"event": "queue", "id": None, "data": {"mine": True}})

        _, _, chunks = read_stream(org["employee"], 3, during=during)
        assert parse(chunks[2])["data"] == {"mine": True}


class TestPollFallback:
    def test_employee(self, client, org):
        make(org["employee"], org["task"])
        client.force_login(org["employee"])
        assert client.get(reverse("events_poll")).json() == {"unread": 1, "queue": None}

    def test_manager_sees_queue_size(self, client, org):
        TaskUpdateFactory(task=org["task"], author=org["employee"])
        client.force_login(org["manager"])
        assert client.get(reverse("events_poll")).json() == {"unread": 0, "queue": 1}

    def test_signed_out(self, client):
        assert client.get(reverse("events_poll")).status_code == 302


class TestPage:
    def test_signed_in_pages_load_the_live_script(self, client, org):
        client.force_login(org["employee"])
        page = client.get(reverse("dashboard:home")).text
        assert f'data-live-url="{reverse("events")}"' in page
        assert "js/live.js" in page

    def test_signed_out_pages_do_not(self, client):
        page = client.get(reverse("accounts:login")).text
        assert "data-live-url" not in page
        assert "js/live.js" not in page

    def test_the_queue_refetches_on_the_live_event(self, client, org):
        client.force_login(org["manager"])
        page = client.get(reverse("reviews:queue")).text
        assert "pt:queue from:body" in page
