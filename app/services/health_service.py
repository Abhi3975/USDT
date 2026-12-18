from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.registry import get_adapter
from app.core.cache import get_cache
from app.core.errors import AppError
from app.models import BlockchainNetwork
from app.schemas.chain import NetworkHealth, ProviderStatus
from app.services.network_service import list_networks

LAG_TOLERANCE_BLOCKS = 5
HEALTH_CACHE_SECONDS = 15


async def network_health(network: BlockchainNetwork, detail: bool) -> NetworkHealth:
    now = datetime.now(UTC)
    if not network.enabled:
        return NetworkHealth(
            network=network.key,
            status="disabled",
            head_block=None,
            final_block=None,
            finality_lag_blocks=None,
            providers_ok=0,
            providers_total=0,
            checked_at=now,
        )
    try:
        probes = await get_adapter(network).health()
    except AppError:  # no endpoints configured
        probes = []
    heads = [p.head_block for p in probes if p.ok and p.head_block is not None]
    finals = [p.final_block for p in probes if p.ok and p.final_block is not None]
    best_head = max(heads) if heads else None
    best_final = max(finals) if finals else None
    ok = sum(p.ok for p in probes)
    status = "down" if ok == 0 else ("ok" if ok == len(probes) else "degraded")
    providers = [
        ProviderStatus(
            host=p.host,
            ok=p.ok,
            latency_ms=p.latency_ms,
            head_block=p.head_block,
            final_block=p.final_block,
            chain_id_ok=p.chain_id_ok,
            lagging=bool(
                p.ok
                and best_head is not None
                and p.head_block is not None
                and best_head - p.head_block > LAG_TOLERANCE_BLOCKS
            ),
            disabled=p.disabled,
            error=p.error,
        )
        for p in probes
    ]
    if any(p.lagging for p in providers) and status == "ok":
        status = "degraded"
    return NetworkHealth(
        network=network.key,
        status=status,
        head_block=best_head,
        final_block=best_final,
        finality_lag_blocks=(best_head - best_final) if best_head and best_final else None,
        providers_ok=ok,
        providers_total=len(probes),
        checked_at=now,
        providers=providers if detail else None,
    )


async def all_health(db: AsyncSession, detail: bool) -> list[NetworkHealth]:
    cache = get_cache()
    key = f"health:{'admin' if detail else 'public'}"
    if (hit := await cache.get(key)) is not None:
        return [NetworkHealth(**h) for h in hit]
    networks = await list_networks(db, include_disabled=detail)
    out = [await network_health(n, detail) for n in networks]
    await cache.set(key, [h.model_dump(mode="json") for h in out], HEALTH_CACHE_SECONDS)
    return out
