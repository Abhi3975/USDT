"""Short-lived JSON cache: Redis when configured, process memory otherwise."""

import json
import time
from typing import Any

from app.core.config import get_settings


class _MemoryCache:
    def __init__(self) -> None:
        self._data: dict[str, tuple[float, str]] = {}

    async def get(self, key: str) -> Any | None:
        item = self._data.get(key)
        if item is None or item[0] < time.monotonic():
            self._data.pop(key, None)
            return None
        return json.loads(item[1])

    async def set(self, key: str, value: Any, ttl: int) -> None:
        if len(self._data) > 10_000:
            self._data.clear()
        self._data[key] = (time.monotonic() + ttl, json.dumps(value))

    async def clear(self) -> None:
        self._data.clear()


class _RedisCache:
    def __init__(self, url: str) -> None:
        from redis.asyncio import from_url

        self._redis = from_url(url)

    async def get(self, key: str) -> Any | None:
        raw = await self._redis.get(f"cache:{key}")
        return None if raw is None else json.loads(raw)

    async def set(self, key: str, value: Any, ttl: int) -> None:
        await self._redis.set(f"cache:{key}", json.dumps(value), ex=ttl)

    async def clear(self) -> None:
        async for key in self._redis.scan_iter("cache:*"):
            await self._redis.delete(key)


_cache: _MemoryCache | _RedisCache | None = None


def get_cache() -> _MemoryCache | _RedisCache:
    global _cache
    if _cache is None:
        url = get_settings().redis_url
        _cache = _RedisCache(url) if url else _MemoryCache()
    return _cache
