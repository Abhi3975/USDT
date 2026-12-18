import asyncio
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.registry import get_adapter
from app.core.cache import get_cache
from app.core.config import get_settings
from app.core.errors import AppError
from app.models import BlockchainNetwork, IndexerCursor, WorkerHeartbeat
from app.models.enums import ChainFamily
from app.schemas.chain import IndexerHealth, NetworkHealth, ProviderStatus
from app.services.heartbeat_service import age_seconds
from app.services.network_service import list_networks

LAG_TOLERANCE_BLOCKS = 5
HEALTH_CACHE_SECONDS = 15

# Typical block intervals, used only to turn a block lag into an approximate time lag.
BLOCK_SECONDS_BY_CHAIN_ID = {1: 12.0, 11155111: 12.0, 56: 0.75, 97: 0.75}
TRON_BLOCK_SECONDS = 3.0


def block_seconds(network: BlockchainNetwork) -> float:
    if network.family == ChainFamily.TRON:
        return TRON_BLOCK_SECONDS
    return BLOCK_SECONDS_BY_CHAIN_ID.get(network.chain_id or 0, 12.0)


def indexer_health(
    network: BlockchainNetwork,
    cursor: IndexerCursor | None,
    beat: WorkerHeartbeat | None,
    head: int | None,
    detail: bool,
) -> IndexerHealth:
    s = get_settings()
    details = (beat.details or {}) if beat else {}
    head = head if head is not None else details.get("head")
    cursor_block = cursor.last_block_number if cursor and cursor.last_block_number >= 0 else None
    lag = max(0, head - cursor_block) if head is not None and cursor_block is not None else None
    lag_s = round(lag * block_seconds(network), 1) if lag is not None else None
    beat_age = age_seconds(beat.last_beat_at) if beat else None
    if beat is None:
        status = "not_running"
    elif beat_age is not None and beat_age > s.heartbeat_stale_seconds:
        status = "stalled"
    elif lag_s is not None and lag_s > s.indexer_lag_alert_seconds:
        status = "lagging"
    else:
        status = "ok"
    return IndexerHealth(
        status=status,
        cursor_block=cursor_block,
        lag_blocks=lag,
        lag_seconds=lag_s,
        last_seen_at=beat.last_beat_at if beat else None,
        last_error=details.get("error") if detail else None,
    )


async def network_health(
    network: BlockchainNetwork,
    detail: bool,
    cursor: IndexerCursor | None = None,
    beat: WorkerHeartbeat | None = None,
) -> NetworkHealth:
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
        indexer=indexer_health(network, cursor, beat, best_head, detail),
    )


async def all_health(db: AsyncSession, detail: bool) -> list[NetworkHealth]:
    cache = get_cache()
    key = f"health:{'admin' if detail else 'public'}"
    if (hit := await cache.get(key)) is not None:
        return [NetworkHealth(**h) for h in hit]
    networks = await list_networks(db, include_disabled=detail)
    cursors = {
        c.network_id: c
        for c in await db.scalars(
            select(IndexerCursor).where(IndexerCursor.indexer_name == "listener")
        )
    }
    beats = {
        b.name: b
        for b in await db.scalars(
            select(WorkerHeartbeat).where(WorkerHeartbeat.name.like("listener:%"))
        )
    }
    out = list(
        await asyncio.gather(
            *(
                network_health(n, detail, cursors.get(n.id), beats.get(f"listener:{n.key}"))
                for n in networks
            )
        )
    )  # networks are probed in parallel; each has its own provider pool
    await cache.set(key, [h.model_dump(mode="json") for h in out], HEALTH_CACHE_SECONDS)
    return out
