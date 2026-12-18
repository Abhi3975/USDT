"""Builds one adapter per network and reuses it (keeping provider health between requests)."""

from collections.abc import Callable

import httpx

from app.chains.evm import EvmAdapter
from app.chains.rpc import Endpoint, ProviderPool
from app.chains.tron import TronAdapter
from app.chains.types import ChainAdapter
from app.core.config import get_settings, rpc_urls_for
from app.core.errors import AppError
from app.models import BlockchainNetwork
from app.models.enums import ChainFamily

_client: httpx.AsyncClient | None = None
_adapters: dict[tuple, ChainAdapter] = {}
_factory_override: Callable[[BlockchainNetwork], ChainAdapter] | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        s = get_settings()
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(s.rpc_timeout_seconds),
            headers={"User-Agent": "usdt-wallet-backend/0.1"},
            follow_redirects=False,
        )
    return _client


def _endpoints(network_key: str) -> list[Endpoint]:
    key = get_settings().trongrid_api_key
    out = []
    for url in rpc_urls_for(network_key):
        ep = Endpoint(url=url)
        if key and ep.host.endswith("trongrid.io"):
            ep.headers = {"TRON-PRO-API-KEY": key.get_secret_value()}
        out.append(ep)
    return out


def _build(network: BlockchainNetwork) -> ChainAdapter:
    endpoints = _endpoints(network.key)
    if not endpoints:
        raise AppError(
            "network_not_configured", f"No RPC endpoints are configured for {network.key}", 503
        )
    pool = ProviderPool(network.key, endpoints, _http())
    if network.family == ChainFamily.EVM:
        assert network.chain_id is not None
        return EvmAdapter(
            network.key,
            network.chain_id,
            network.finality_mode,
            network.confirmations_required,
            pool,
        )
    return TronAdapter(network.key, pool)


def get_adapter(network: BlockchainNetwork) -> ChainAdapter:
    if _factory_override is not None:
        return _factory_override(network)
    cache_key = (
        network.key,
        network.family,
        network.chain_id,
        network.finality_mode,
        network.confirmations_required,
    )
    if cache_key not in _adapters:
        _adapters[cache_key] = _build(network)
    return _adapters[cache_key]


def override_adapter_factory(factory: Callable[[BlockchainNetwork], ChainAdapter] | None) -> None:
    """For tests: route every network to a fake adapter (None restores real adapters)."""
    global _factory_override
    _factory_override = factory


async def close_adapters() -> None:
    global _client
    _adapters.clear()
    if _client is not None:
        await _client.aclose()
        _client = None
