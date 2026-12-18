import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, status
from sqlalchemy import func, select

from app.api.deps import DB, Admin, Ctx, Paging
from app.api.v1.registry import token_out
from app.chains.addresses import InvalidAddressError, normalize_address
from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.core.config import get_settings
from app.core.errors import AppError, not_found
from app.core.security import utcnow
from app.models import (
    AuditLog,
    BlockchainNetwork,
    IndexerBlock,
    IndexerCursor,
    ReconciliationFinding,
    SystemAlert,
    TokenRegistry,
)
from app.models.enums import ChainFamily
from app.schemas.audit import AuditLogOut
from app.schemas.chain import NetworkHealth, NetworkOut, TokenCreate, TokenOut, TokenVerify
from app.schemas.common import Page
from app.schemas.indexer import FindingOut, IndexerOut, ReplayOut, ReplayRequest, ResolveFinding
from app.schemas.monitoring import AlertOut, SystemStatus
from app.services import (
    audit,
    health_service,
    indexer_service,
    monitoring_service,
    network_service,
    registry_service,
    status_service,
)
from app.services.balance_service import chain_error

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/audit-logs", response_model=Page[AuditLogOut])
async def audit_logs(
    _: Admin,
    db: DB,
    paging: Paging,
    action: str | None = None,
    actor_user_id: uuid.UUID | None = None,
    since: datetime | None = None,
):
    q = select(AuditLog)
    if action:
        q = q.where(AuditLog.action.startswith(action))
    if actor_user_id:
        q = q.where(AuditLog.actor_user_id == actor_user_id)
    if since:
        q = q.where(AuditLog.created_at >= since)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = await db.scalars(
        q.order_by(AuditLog.created_at.desc()).limit(paging.limit).offset(paging.offset)
    )
    items = [AuditLogOut.model_validate(r) for r in rows]
    return Page(items=items, total=total or 0, limit=paging.limit, offset=paging.offset)


@router.get("/networks", response_model=list[NetworkOut])
async def all_networks(_: Admin, db: DB):
    return await network_service.list_networks(db, include_disabled=True)


@router.get("/tokens", response_model=list[TokenOut])
async def all_tokens(_: Admin, db: DB):
    """Every registry entry, including disabled and not-yet-verified ones."""
    return [token_out(t) for t in await network_service.list_tokens(db, include_disabled=True)]


@router.post("/tokens", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
async def add_token(data: TokenCreate, admin: Admin, db: DB, ctx: Ctx):
    """Add a token contract (disabled). Symbol, name and decimals are read from the chain."""
    return token_out(await registry_service.add_token(db, admin.id, data, ctx))


@router.post("/tokens/{token_id}/verify", response_model=TokenOut)
async def verify_token(token_id: uuid.UUID, data: TokenVerify, admin: Admin, db: DB, ctx: Ctx):
    """Record where the address was verified. Re-reads the contract; decimals must agree."""
    return token_out(await registry_service.verify_token(db, admin.id, token_id, data, ctx))


@router.post("/tokens/{token_id}/enable", response_model=TokenOut)
async def enable_token(token_id: uuid.UUID, admin: Admin, db: DB, ctx: Ctx):
    return token_out(await registry_service.set_enabled(db, admin.id, token_id, True, ctx))


@router.post("/tokens/{token_id}/disable", response_model=TokenOut)
async def disable_token(token_id: uuid.UUID, admin: Admin, db: DB, ctx: Ctx):
    return token_out(await registry_service.set_enabled(db, admin.id, token_id, False, ctx))


@router.get("/blockchain-status", response_model=list[NetworkHealth])
async def blockchain_status(_: Admin, db: DB):
    """Every network, with per-provider latency, head and final blocks, chain-id check and lag."""
    return await health_service.all_health(db, detail=True)


# -- indexers and reconciliation (Phase 4) --------------------------------------------------------


@router.get("/indexers", response_model=list[IndexerOut])
async def indexers(_: Admin, db: DB):
    """Persisted listener cursors: where each network's listener resumes after a restart."""
    stored = (
        select(IndexerBlock.network_id, IndexerBlock.indexer_name, func.count().label("n"))
        .group_by(IndexerBlock.network_id, IndexerBlock.indexer_name)
        .subquery()
    )
    rows = await db.execute(
        select(IndexerCursor, BlockchainNetwork.key, stored.c.n)
        .join(BlockchainNetwork, BlockchainNetwork.id == IndexerCursor.network_id)
        .outerjoin(
            stored,
            (stored.c.network_id == IndexerCursor.network_id)
            & (stored.c.indexer_name == IndexerCursor.indexer_name),
        )
        .order_by(BlockchainNetwork.key)
    )
    return [
        IndexerOut(
            network=key,
            indexer=c.indexer_name,
            last_block_number=c.last_block_number,
            last_block_hash=c.last_block_hash,
            stored_block_hashes=n or 0,
            updated_at=c.updated_at,
        )
        for c, key, n in rows
    ]


@router.post("/indexers/{network}/replay", response_model=ReplayOut)
async def replay(network: str, data: ReplayRequest, admin: Admin, db: DB, ctx: Ctx):
    """Re-scan a block range (idempotent; the listener cursor doesn't move). Use after an outage
    or for a reconciliation finding. Ranges are capped like automatic replays."""
    net = await network_service.get_network(db, network)
    s = get_settings()
    cap = (
        s.reconcile_max_replay_blocks_evm
        if net.family == ChainFamily.EVM
        else s.reconcile_max_replay_blocks_tron
    )
    if data.to_block - data.from_block + 1 > cap:
        raise AppError("range_too_large", f"At most {cap} blocks per replay on {network}", 422)
    watched = None
    if data.address:
        try:
            watched = {normalize_address(net.family, data.address)}
        except InvalidAddressError as exc:
            raise AppError("invalid_address", str(exc), 422) from None
    audit.record(
        db,
        "indexer.replay_requested",
        ctx,
        actor_user_id=admin.id,
        target_type="network",
        target_id=net.id,
        network=network,
        from_block=data.from_block,
        to_block=data.to_block,
        address=data.address,
    )
    await db.commit()
    try:
        res = await indexer_service.replay(network, data.from_block, data.to_block, watched)
    except (ChainUnavailableError, ChainCallError) as exc:
        raise chain_error(network, exc) from None
    return ReplayOut(
        network=network,
        from_block=data.from_block,
        to_block=data.to_block,
        transfers=res.transfers,
        new_transactions=res.new_transactions,
        verified=res.verified,
        deferred=res.deferred,
    )


def _finding_out(f: ReconciliationFinding, key: str, token: TokenRegistry) -> FindingOut:
    return FindingOut(
        id=f.id,
        network=key,
        token_symbol=token.symbol,
        token_contract=token.contract_address,
        address=f.address,
        from_block=f.from_block,
        to_block=f.to_block,
        chain_delta_raw=str(int(f.chain_delta_raw)),
        indexed_delta_raw=str(int(f.indexed_delta_raw)),
        kind=f.kind,
        status=f.status,
        details=f.details,
        created_at=f.created_at,
        resolved_at=f.resolved_at,
        resolution_note=f.resolution_note,
    )


@router.get("/reconciliation/findings", response_model=Page[FindingOut])
async def findings(
    _: Admin,
    db: DB,
    paging: Paging,
    status_filter: Annotated[str | None, Query(alias="status")] = "open",
):
    q = (
        select(ReconciliationFinding, BlockchainNetwork.key, TokenRegistry)
        .join(BlockchainNetwork, BlockchainNetwork.id == ReconciliationFinding.network_id)
        .join(TokenRegistry, TokenRegistry.id == ReconciliationFinding.token_id)
    )
    if status_filter:
        q = q.where(ReconciliationFinding.status == status_filter)
    total = await db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = await db.execute(
        q.order_by(ReconciliationFinding.created_at.desc())
        .limit(paging.limit)
        .offset(paging.offset)
    )
    items = [_finding_out(f, key, token) for f, key, token in rows]
    return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)


@router.post("/reconciliation/findings/{finding_id}/resolve", response_model=FindingOut)
async def resolve_finding(
    finding_id: uuid.UUID, data: ResolveFinding, admin: Admin, db: DB, ctx: Ctx
):
    row = (
        await db.execute(
            select(ReconciliationFinding, BlockchainNetwork.key, TokenRegistry)
            .join(BlockchainNetwork, BlockchainNetwork.id == ReconciliationFinding.network_id)
            .join(TokenRegistry, TokenRegistry.id == ReconciliationFinding.token_id)
            .where(ReconciliationFinding.id == finding_id)
            .with_for_update(of=ReconciliationFinding)
        )
    ).first()
    if row is None:
        raise not_found("Finding")
    f, key, token = row
    if f.status != "open":
        raise AppError("already_resolved", "This finding is already resolved", 409)
    f.status, f.resolved_at, f.resolved_by, f.resolution_note = (
        "resolved",
        utcnow(),
        admin.id,
        data.note,
    )
    audit.record(
        db,
        "reconciliation.resolved",
        ctx,
        actor_user_id=admin.id,
        target_type="reconciliation_finding",
        target_id=f.id,
        note=data.note,
    )
    await db.commit()
    return _finding_out(f, key, token)


# -- system status, alerts (Phase 5) --------------------------------------------------------------


@router.get("/status", response_model=SystemStatus)
async def system_status(_: Admin, db: DB):
    """Everything at a glance: networks (providers + listener), workers, backlog, open alerts."""
    return await status_service.system_status(db)


@router.get("/alerts", response_model=Page[AlertOut])
async def alerts(
    _: Admin,
    db: DB,
    paging: Paging,
    active: bool = True,
    severity: Literal["critical", "warning", "info"] | None = None,
):
    q = select(SystemAlert)
    q = q.where(
        SystemAlert.resolved_at.is_(None) if active else SystemAlert.resolved_at.is_not(None)
    )
    if severity:
        q = q.where(SystemAlert.severity == severity)
    total = await db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = await db.scalars(
        q.order_by(SystemAlert.last_seen_at.desc()).limit(paging.limit).offset(paging.offset)
    )
    items = [status_service.alert_out(a) for a in rows]
    return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)


@router.post("/alerts/evaluate", response_model=list[AlertOut])
async def evaluate_alerts(admin: Admin, db: DB, ctx: Ctx):
    """Run the monitoring rules now (the monitor worker does this every minute)."""
    await monitoring_service.run_once(db)
    audit.record(db, "monitoring.evaluated", ctx, actor_user_id=admin.id)
    await db.commit()
    return (await status_service.system_status(db)).alerts
