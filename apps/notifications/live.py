"""Live delivery over Server-Sent Events (architecture.md §5.5.1).

Two halves:

* `publish()` — sync, called by whoever changed something (web process or
  Celery worker), *after* the change is committed. Write first, then publish:
  the database is the record, the event only says "look again".
* `Hub` — one per ASGI process. It holds the process's open streams and ONE
  Redis pattern subscription, and fans each message out in memory to the
  streams of the user it is addressed to. Never one Redis connection per
  browser.

Events are addressed to one user and carry nothing that user couldn't already
see: a notification's own text and link (recipient-only), or a bare "your review
queue changed" — the page then refetches through its normal policy-checked view.

Publishing never raises into the caller. If Redis is down, the action that
triggered it still succeeds; the bell catches up on the next page load or the
next reconnect.
"""

import asyncio
import json
import logging
from collections import defaultdict

import redis
import redis.asyncio as aioredis
from django.conf import settings

logger = logging.getLogger(__name__)

CHANNEL_PREFIX = "pt:user:"
PATTERN = f"{CHANNEL_PREFIX}*"

#: Per-stream backlog. A browser that falls this far behind is disconnected and
#: catches up from Last-Event-ID when it reconnects.
QUEUE_SIZE = 100

_client = None


def _redis():
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            settings.REDIS_URL, socket_connect_timeout=0.5, socket_timeout=0.5
        )
    return _client


def publish(user_ids, event, data=None, event_id=None):
    """Send `event` to each user's open streams. Returns how many were sent."""
    if not settings.LIVE_EVENTS_ENABLED:
        return 0
    message = json.dumps({"event": event, "data": data or {}, "id": event_id})
    sent = 0
    for user_id in {str(u) for u in user_ids}:
        try:
            _redis().publish(f"{CHANNEL_PREFIX}{user_id}", message)
            sent += 1
        except redis.RedisError:
            logger.warning("Live event %s for %s not published (Redis unavailable)", event, user_id)
    return sent


def event_id_for(notification):
    """A notification's stream id: microseconds since the epoch, so ids order
    the same way rows do and Last-Event-ID can resume from one."""
    return str(int(notification.created_at.timestamp() * 1_000_000))


# ---------------------------------------------------------------------------
# The per-process hub (ASGI only)
# ---------------------------------------------------------------------------


class Subscriber:
    def __init__(self):
        self.queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.overflowed = False


class Hub:
    def __init__(self):
        self._subscribers = defaultdict(set)
        self._reader = None

    @property
    def connections(self):
        return sum(len(s) for s in self._subscribers.values())

    def subscribe(self, user_id):
        sub = Subscriber()
        self._subscribers[str(user_id)].add(sub)
        self._ensure_reader()
        return sub

    def unsubscribe(self, user_id, sub):
        subs = self._subscribers.get(str(user_id))
        if subs is not None:
            subs.discard(sub)
            if not subs:
                del self._subscribers[str(user_id)]

    def dispatch(self, user_id, message):
        for sub in list(self._subscribers.get(str(user_id), ())):
            try:
                sub.queue.put_nowait(message)
            except asyncio.QueueFull:
                sub.overflowed = True  # the stream ends; the browser reconnects and catches up

    def _ensure_reader(self):
        if not settings.LIVE_EVENTS_ENABLED:
            return
        loop = asyncio.get_running_loop()
        if self._reader is None or self._reader.done() or self._reader.get_loop() is not loop:
            self._reader = loop.create_task(self._read())

    async def _read(self):
        """Hold the process's single subscription; reconnect with backoff."""
        delay = 1
        while True:
            client = aioredis.Redis.from_url(settings.REDIS_URL)
            try:
                pubsub = client.pubsub()
                await pubsub.psubscribe(PATTERN)
                delay = 1
                async for message in pubsub.listen():
                    if message.get("type") != "pmessage":
                        continue
                    channel = message["channel"]
                    if isinstance(channel, bytes):
                        channel = channel.decode()
                    try:
                        payload = json.loads(message["data"])
                    except (TypeError, ValueError):
                        continue
                    self.dispatch(channel.removeprefix(CHANNEL_PREFIX), payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Live event subscription lost; retrying in %ss", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
            finally:
                await client.aclose()


hub = Hub()
