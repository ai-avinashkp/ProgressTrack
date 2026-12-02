"""GET /events/ — the live event stream (architecture.md §5.5.1), and its polling fallback.

Why this is a small ASGI app and not a Django view
--------------------------------------------------
Django's ASGI handler runs every request inside its own "thread-sensitive
context": the first piece of sync code a request touches (any classic
middleware does) gets a dedicated OS thread, kept until the response ends. A
stream's response never ends, so as a Django view each open tab held an idle
thread and its database connection — measured at 1,001 threads for 1,000
streams. That is the one thing §5.5.1 says must not happen.

So config/asgi.py routes /events/ here, ahead of Django. The sync work —
reading the session, loading the user, the hello/catch-up queries — runs on the
shared thread pool and gives its database connection back each time. Between
events a stream is one coroutine and one queue: no thread, no connection.

Authentication is still Django's own code: the configured session store and
`django.contrib.auth.get_user`, which checks the session's auth hash (so a
password change or sign-out elsewhere ends access). It runs once, at connect.
Streams are closed after LIVE_MAX_STREAM_SECONDS; EventSource reconnects by
itself, which authenticates again — a deactivated account loses its stream
within that window without a per-heartbeat query.

Under WSGI (runserver) the Django view `events` answers 204 — EventSource treats
that as "don't reconnect" and the page polls `events/poll/` every 60 s instead.
"""

import asyncio
import json
from datetime import UTC, datetime
from functools import partial
from http.cookies import SimpleCookie
from importlib import import_module
from types import SimpleNamespace

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.http.request import split_domain_port, validate_host
from django.views.decorators.http import require_GET

from apps.core import policy
from apps.reviews.services import review_queue

from .live import event_id_for, hub
from .models import Notification
from .services import unread_count

#: Where config/asgi.py mounts the stream. Must match the "events" URL.
EVENTS_PATH = "/events/"
#: A comment line this often keeps proxies from timing the connection out.
HEARTBEAT_SECONDS = 25
#: Notifications replayed on reconnect, at most.
CATCH_UP_LIMIT = 50

#: Sync work runs on the shared pool, never a thread of its own (see above).
run_sync = partial(sync_to_async, thread_sensitive=False)


def _release_db():
    """Give the pool thread's database connection back. Skipped inside a
    transaction (tests wrap everything in one)."""
    if not connection.in_atomic_block:
        connection.close()


def sse(event, data, event_id=None):
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, separators=(',', ':'))}")
    return "\n".join(lines) + "\n\n"


def notification_payload(notification, unread):
    return {"message": notification.message, "link": notification.link, "unread": unread}


def _parse_event_id(raw):
    try:
        return datetime.fromtimestamp(int(raw) / 1_000_000, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _authenticate(session_key):
    """The signed-in, active user for this session key, or None."""
    try:
        store = import_module(settings.SESSION_ENGINE).SessionStore(session_key)
        user = get_user(SimpleNamespace(session=store))
        return user if user.is_authenticated and user.is_active else None
    finally:
        _release_db()


def _hello(user):
    try:
        latest = Notification.objects.for_user(user).order_by("-created_at").first()
        return unread_count(user), (event_id_for(latest) if latest else None)
    finally:
        _release_db()


def _since(user, moment):
    try:
        rows = list(
            Notification.objects.for_user(user)
            .filter(created_at__gt=moment)
            .order_by("created_at")[:CATCH_UP_LIMIT]
        )
        return rows, unread_count(user)
    finally:
        _release_db()


async def _stream(user, sub, last_event_id):
    """The text of one stream. Ends at the lifetime cap or on overflow; the
    `finally` unsubscribes however it ends (including cancellation on disconnect)."""
    loop = asyncio.get_running_loop()
    try:
        yield "retry: 5000\n\n"  # reconnect after 5 s if the connection drops

        unread, latest_id = await run_sync(_hello)(user)
        yield sse("hello", {"unread": unread}, latest_id)
        sent_upto = int(latest_id) if latest_id else 0

        since = _parse_event_id(last_event_id)
        if since is not None:
            rows, unread = await run_sync(_since)(user, since)
            for n in rows:
                yield sse("notification", notification_payload(n, unread), event_id_for(n))

        deadline = loop.time() + settings.LIVE_MAX_STREAM_SECONDS
        while loop.time() < deadline and not sub.overflowed:
            try:
                message = await asyncio.wait_for(sub.queue.get(), HEARTBEAT_SECONDS)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            event_id = message.get("id")
            if event_id is not None:
                if int(event_id) <= sent_upto:
                    continue  # already delivered by hello / catch-up
                sent_upto = int(event_id)
            yield sse(message["event"], message.get("data") or {}, event_id)
    finally:
        hub.unsubscribe(user.pk, sub)


# ---------------------------------------------------------------------------
# The ASGI app
# ---------------------------------------------------------------------------

STREAM_HEADERS = [
    (b"content-type", b"text/event-stream; charset=utf-8"),
    (b"cache-control", b"no-cache, no-transform"),
    (b"x-accel-buffering", b"no"),  # nginx: don't buffer the stream
    (b"x-content-type-options", b"nosniff"),
]


async def _plain(send, status):
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"text/plain"), (b"content-length", b"0")],
        }
    )
    await send({"type": "http.response.body", "body": b""})


async def _until_disconnect(receive):
    while (await receive())["type"] != "http.disconnect":
        pass


def _session_key(cookie_header):
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return None
    morsel = jar.get(settings.SESSION_COOKIE_NAME)
    return morsel.value if morsel else None


async def event_stream(scope, receive, send):
    if scope["method"] != "GET":
        return await _plain(send, 405)

    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
    domain, _port = split_domain_port(headers.get("host", ""))
    if not domain or not validate_host(domain, settings.ALLOWED_HOSTS):
        return await _plain(send, 400)

    key = _session_key(headers.get("cookie", ""))
    user = await run_sync(_authenticate)(key) if key else None
    if user is None:
        return await _plain(send, 403)

    # Subscribe *before* reading the catch-up so nothing slips between the two;
    # duplicates are dropped by id in _stream.
    sub = hub.subscribe(user.pk)
    chunks = _stream(user, sub, headers.get("last-event-id"))
    disconnected = asyncio.ensure_future(_until_disconnect(receive))
    try:
        await send({"type": "http.response.start", "status": 200, "headers": STREAM_HEADERS})
        while True:
            nxt = asyncio.ensure_future(anext(chunks))
            done, _ = await asyncio.wait({nxt, disconnected}, return_when=asyncio.FIRST_COMPLETED)
            if disconnected in done:  # the tab went away: stop now, not at the next heartbeat
                nxt.cancel()
                await asyncio.gather(nxt, return_exceptions=True)  # let it unwind first
                return
            try:
                chunk = nxt.result()
            except StopAsyncIteration:
                break
            await send({"type": "http.response.body", "body": chunk.encode(), "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})
    finally:
        disconnected.cancel()
        await chunks.aclose()
        hub.unsubscribe(user.pk, sub)


# ---------------------------------------------------------------------------
# Django views
# ---------------------------------------------------------------------------


def events(request):
    """Reached only under WSGI — under ASGI, config/asgi.py sends /events/ to
    event_stream first. WSGI can't hold a stream, so: 204, and the page polls."""
    return HttpResponse(status=204)


@login_required
@require_GET
def poll(request):
    """The fallback when the stream is unavailable: the same two facts, every 60 s."""
    data = {"unread": unread_count(request.user), "queue": None}
    if policy.can_view_review_queue(request.user):
        data["queue"] = review_queue(request.user).count()
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response
