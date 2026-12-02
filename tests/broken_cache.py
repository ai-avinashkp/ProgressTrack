"""A cache backend that behaves like Redis when it is down: every call raises."""

import redis
from django.core.cache.backends.base import BaseCache


class BrokenCache(BaseCache):
    def __init__(self, location, params):
        super().__init__(params)

    def _down(self, *args, **kwargs):
        raise redis.ConnectionError("Error 111 connecting to 127.0.0.1:6379. Connection refused.")

    add = get = set = touch = delete = has_key = incr = clear = _down
    get_many = set_many = delete_many = _down


class FullCache(BaseCache):
    """Redis at its memory cap with noeviction: reads work, writes are refused."""

    def __init__(self, location, params):
        super().__init__(params)
        self._data = {}

    def get(self, key, default=None, version=None):
        return self._data.get(self.make_key(key, version), default)

    def has_key(self, key, version=None):
        return self.make_key(key, version) in self._data

    def _full(self, *args, **kwargs):
        raise redis.ResponseError("OOM command not allowed when used memory > 'maxmemory'.")

    add = set = touch = incr = _full

    def delete(self, key, version=None):
        return self._data.pop(self.make_key(key, version), None) is not None
