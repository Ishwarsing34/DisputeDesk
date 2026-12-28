"""Redis: speed, not truth. Every helper has a defined behaviour for when Redis is down."""

import json
import logging
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

log = logging.getLogger(__name__)

_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"


async def _count(pipe: Any, name: str, window_s: int) -> tuple[int, bool]:
    pipe.incr(name)
    pipe.expire(name, window_s * 2)
    count, expiry = await pipe.execute()
    return count, expiry


class LockUnavailable(Exception):
    """Redis could not be reached, so nobody can say who holds the lock."""


class LockBusy(Exception):
    """Someone else is working on this refund."""


class Cache:
    def __init__(self, url: str) -> None:
        self._redis: Redis = Redis.from_url(
            url, decode_responses=True, socket_timeout=1, socket_connect_timeout=1
        )
        self._local: dict[str, tuple[int, int]] = {}

    async def close(self) -> None:
        await self._redis.aclose()

    async def ping(self) -> bool:
        try:
            return bool(await self._redis.ping())
        except (RedisError, OSError):
            return False

    async def get_json(self, key: str) -> Any | None:
        try:
            raw = await self._redis.get(key)
        except (RedisError, OSError):
            return None
        return None if raw is None else json.loads(raw)

    async def set_json(self, key: str, value: Any, ttl_s: int) -> None:
        try:
            await self._redis.set(key, json.dumps(value), ex=ttl_s)
        except (RedisError, OSError):
            log.warning("cache write skipped", extra={"key": key})

    async def delete(self, *keys: str) -> None:
        try:
            await self._redis.delete(*keys)
        except (RedisError, OSError):
            log.warning("cache delete skipped")

    async def allow(self, key: str, limit: int, window_s: int = 60) -> bool:
        """Fixed-window rate limit. Falls back to a per-process counter without Redis."""
        window = int(time.time()) // window_s
        name = f"rate:{key}:{window}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                count, _ = await _count(pipe, name, window_s)
            return int(count) <= limit
        except (RedisError, OSError):
            seen_window, seen = self._local.get(key, (window, 0))
            seen = seen + 1 if seen_window == window else 1
            if len(self._local) > 10_000:
                self._local.clear()
            self._local[key] = (window, seen)
            return seen <= limit

    @asynccontextmanager
    async def lock(self, name: str, ttl_s: int = 30) -> AsyncIterator[None]:
        token = secrets.token_hex(8)
        key = f"lock:{name}"
        try:
            taken = await self._redis.set(key, token, nx=True, ex=ttl_s)
        except (RedisError, OSError) as exc:
            raise LockUnavailable(name) from exc
        if not taken:
            raise LockBusy(name)
        try:
            yield
        finally:
            try:
                await self._redis.eval(_RELEASE, 1, key, token)  # type: ignore[misc]
            except (RedisError, OSError):
                log.warning("lock release skipped; it will expire", extra={"key": key})
