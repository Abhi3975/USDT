"""Provider pool: try RPC endpoints in order, fail over on transient errors, cool down bad ones.

Patterned on Bitcart's MultipleProviderRPC (MIT, github.com/bitcart/bitcart), rewritten on httpx
without web3.py. Endpoint URLs can contain provider API keys, so only the host is ever logged or
returned by the API.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)
T = TypeVar("T")


class ProviderError(Exception):
    """Transient or provider-specific failure: worth retrying on another endpoint."""


class WrongChainError(ProviderError):
    """The endpoint serves a different chain than configured. It is disabled until restart."""


class ChainCallError(Exception):
    """Deterministic answer from the chain (e.g. a reverted call). Other endpoints would agree."""


class ChainUnavailableError(Exception):
    def __init__(self, network: str, errors: list[str]):
        super().__init__(f"All RPC providers failed for {network}")
        self.network = network
        self.errors = errors


@dataclass
class Endpoint:
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    failures: int = 0
    cooldown_until: float = 0.0
    disabled_reason: str | None = None  # set permanently (e.g. wrong chain)
    identity_checked: bool = False
    last_error: str | None = None
    last_latency_ms: int | None = None
    last_ok_at: float | None = None
    log_range: int | None = None  # largest eth_getLogs block span this provider accepted

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or "unknown"

    @property
    def available(self) -> bool:
        return self.disabled_reason is None and time.monotonic() >= self.cooldown_until


class ProviderPool:
    MAX_COOLDOWN = 60.0

    def __init__(self, network: str, endpoints: list[Endpoint], client: httpx.AsyncClient):
        if not endpoints:
            raise ValueError(f"No RPC endpoints configured for {network}")
        self.network = network
        self.endpoints = endpoints
        self.client = client

    def _ordered(self) -> list[Endpoint]:
        usable = [e for e in self.endpoints if e.disabled_reason is None]
        # Healthy endpoints in configured order first; cooled-down ones are a last resort.
        return [e for e in usable if e.available] + [e for e in usable if not e.available]

    def _ok(self, ep: Endpoint, started: float) -> None:
        ep.failures = 0
        ep.cooldown_until = 0.0
        ep.last_error = None
        ep.last_latency_ms = int((time.monotonic() - started) * 1000)
        ep.last_ok_at = time.time()

    def _fail(self, ep: Endpoint, exc: Exception) -> None:
        ep.failures += 1
        ep.last_error = f"{type(exc).__name__}: {exc}"[:300]
        if isinstance(exc, WrongChainError):
            ep.disabled_reason = str(exc)
            log.error("Disabling %s endpoint %s: %s", self.network, ep.host, exc)
        else:
            ep.cooldown_until = time.monotonic() + min(self.MAX_COOLDOWN, 2.0**ep.failures)
            log.warning("%s endpoint %s failed (%s)", self.network, ep.host, ep.last_error)

    async def run(self, fn: Callable[[Endpoint], Awaitable[T]]) -> T:
        """Run fn against one endpoint at a time until one succeeds.

        Everything inside fn talks to the same endpoint, so multi-call reads (block number, then a
        call pinned to that block) stay consistent.
        """
        errors: list[str] = []
        for ep in self._ordered():
            started = time.monotonic()
            try:
                result = await fn(ep)
            except ProviderError as exc:
                self._fail(ep, exc)
                errors.append(f"{ep.host}: {exc}")
                continue
            self._ok(ep, started)
            return result
        raise ChainUnavailableError(self.network, errors)

    async def each(
        self, fn: Callable[[Endpoint], Awaitable[T]]
    ) -> list[tuple[Endpoint, T | Exception]]:
        """Run fn on every endpoint concurrently (health checks). Never raises."""

        async def one(ep: Endpoint) -> tuple[Endpoint, T | Exception]:
            started = time.monotonic()
            try:
                result = await fn(ep)
            except (ProviderError, ChainCallError) as exc:
                self._fail(ep, exc)
                return ep, exc
            self._ok(ep, started)
            return ep, result

        return list(await asyncio.gather(*(one(e) for e in self.endpoints)))

    # -- transport helpers ------------------------------------------------------------------------

    async def post_json(self, ep: Endpoint, url: str, payload: Any) -> Any:
        try:
            resp = await self.client.post(url, json=payload, headers=ep.headers)
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"transport error: {type(exc).__name__}") from exc
        if resp.status_code == 429:
            raise ProviderError("rate limited (HTTP 429)")
        if resp.status_code >= 400:
            # Some providers return a JSON-RPC error object with a 4xx status (e.g. "range too
            # large"). Hand that to the caller so it can react to the message itself.
            if resp.status_code < 500:
                try:
                    body = resp.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and isinstance(body.get("error"), dict):
                    return body
            raise ProviderError(f"HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise ProviderError("response is not JSON") from exc
