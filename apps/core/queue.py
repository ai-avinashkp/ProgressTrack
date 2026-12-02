"""Queue a Celery job, or run it here if the broker can't be reached.

Redis is also the broker. If it is down (or full — `noeviction` refuses the
write), `.delay()` raises inside the request that triggered the job: a sign-up
would 500 because its verification email couldn't be *queued*. `enqueue()`
catches that and runs the job inline instead — slower for that one request,
but the email still goes and the thumbnail still gets made. Every job is
idempotent (hard rule 7), so running it here rather than on a worker is safe.

Publishing is kept short when the broker is down: CELERY_BROKER_CONNECTION_TIMEOUT
and CELERY_TASK_PUBLISH_RETRY_POLICY (settings/base.py) bound the wait.
"""

import logging

from kombu.exceptions import OperationalError
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


def enqueue(task, *args):
    try:
        return task.delay(*args)
    except (OperationalError, RedisError, ConnectionError, TimeoutError) as exc:
        logger.warning("Broker unavailable (%s); running %s inline", type(exc).__name__, task.name)
        # Run here; throw=False keeps a failure in the result, never in the request.
        return task.apply(args=args, throw=False)
