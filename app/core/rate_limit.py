"""Fixed-window rate limiting: Redis when REDIS_URL is set, in-process memory otherwise.

The in-memory backend is only correct for a single process; use Redis for anything real.
"""

import asyncio
import time
from typing import Protocol

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import AppError


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        """Count one request. Return (allowed, seconds until the window resets)."""

    async def reset(self) -> None: ...


class MemoryRateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, tuple[int, float]] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        now = time.monotonic()
        async with self._lock:
            count, reset_at = self._buckets.get(key, (0, now + window))
            if now >= reset_at:
                count, reset_at = 0, now + window
            count += 1
            self._buckets[key] = (count, reset_at)
            return count <= limit, max(1, int(reset_at - now))

    async def reset(self) -> None:
        async with self._lock:
            self._buckets.clear()


class RedisRateLimiter:
    def __init__(self, url: str) -> None:
        from redis.asyncio import from_url

        self._redis = from_url(url)

    async def hit(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        full = f"rl:{key}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(full)
            pipe.expire(full, window, nx=True)
            pipe.ttl(full)
            count, _, ttl = await pipe.execute()
        return int(count) <= limit, max(1, int(ttl))

    async def reset(self) -> None:
        async for key in self._redis.scan_iter("rl:*"):
            await self._redis.delete(key)


_limiter: RateLimiter | None = None


def get_rate_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        url = get_settings().redis_url
        _limiter = RedisRateLimiter(url) if url else MemoryRateLimiter()
    return _limiter


def client_ip(request: Request) -> str:
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def enforce(key: str, limit: int, window: int | None = None) -> None:
    window = window or get_settings().rate_limit_window_seconds
    allowed, retry_after = await get_rate_limiter().hit(key, limit, window)
    if not allowed:
        raise AppError(
            "rate_limited",
            "Too many requests, try again later",
            429,
            details={"retry_after_seconds": retry_after},
            headers={"Retry-After": str(retry_after)},
        )
