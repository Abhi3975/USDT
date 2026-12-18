import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import StreamingResponse

from app.api.deps import DB, Auth, Ctx, Paging
from app.core.config import get_settings
from app.core.errors import not_found
from app.core.rate_limit import enforce
from app.schemas.transaction import (
    ChainLookupOut,
    PrepareOut,
    PrepareRequest,
    SubmitRequest,
    TransactionOut,
    TransactionPage,
    VerifyRequest,
)
from app.services import history_service, transaction_service, verification_service
from app.services.history_service import HistoryFilter, parse_statuses
from app.services.network_service import get_network
from app.services.wallet_service import get_user_wallet

router = APIRouter(prefix="/transactions", tags=["transactions"])


@router.post("/prepare", response_model=PrepareOut, status_code=status.HTTP_201_CREATED)
async def prepare(
    data: PrepareRequest,
    current: Auth,
    db: DB,
    ctx: Ctx,
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", min_length=8, max_length=128, pattern=r"^[!-~]+$"),
    ] = None,
):
    """Validate a send (address, amount precision, on-chain balance, fee) and return the unsigned
    contract call for the user's wallet. Nothing is signed or broadcast here.

    Send an `Idempotency-Key` header to make retries safe: the same key and body return the
    original intent; the same key with a different body is rejected."""
    await enforce(f"tx:user:{current.id}", get_settings().rate_limit_tx_per_window)
    return await transaction_service.prepare(db, current.id, data, ctx, idempotency_key)


@router.post("/submit", response_model=TransactionOut)
async def submit(data: SubmitRequest, current: Auth, db: DB, ctx: Ctx):
    """Record the hash of a transaction the wallet broadcast. The backend then derives sender,
    recipient, token and amount from the chain itself; nothing the client claims is trusted."""
    await enforce(f"tx:user:{current.id}", get_settings().rate_limit_tx_per_window)
    tx, deferred = await transaction_service.submit(db, current.id, data, ctx)
    return await transaction_service.to_out(db, current.id, tx, detail=True, deferred=deferred)


@router.post("/verify", response_model=TransactionOut)
async def verify(data: VerifyRequest, current: Auth, db: DB):
    """Re-check a recorded transaction against the chain now."""
    await enforce(f"tx:user:{current.id}", get_settings().rate_limit_tx_per_window)
    network = await get_network(db, data.network)
    tx_hash = verification_service.normalize_tx_hash(network.family, data.transaction_hash)
    tx = await transaction_service.find_visible_by_hash(db, current.id, network, tx_hash)
    if tx is None:
        raise not_found("Transaction")
    locked = await verification_service.lock_transaction(db, tx.id)
    assert locked is not None
    tx = await verification_service.verify(db, locked)
    return await transaction_service.to_out(db, current.id, tx, detail=True)


async def _history_filter(
    db, user_id, network, status_filter, direction, token, wallet_id, since, until
) -> HistoryFilter:
    net = await get_network(db, network, require_enabled=False) if network else None
    if wallet_id is not None:
        await get_user_wallet(db, user_id, wallet_id)  # 404 unless it's yours
    return HistoryFilter(
        network=net,
        statuses=parse_statuses(status_filter),
        direction=direction,
        token_contract=token,
        wallet_id=wallet_id,
        since=since,
        until=until,
    )


@router.get("", response_model=TransactionPage)
async def list_transactions(
    current: Auth,
    db: DB,
    paging: Paging,
    network: str | None = None,
    status_filter: Annotated[
        str | None, Query(alias="status", max_length=80, description="e.g. PENDING,CONFIRMED")
    ] = None,
    direction: Literal["incoming", "outgoing", "self"] | None = None,
    token: Annotated[str | None, Query(max_length=64, description="Token contract")] = None,
    wallet_id: uuid.UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
):
    """Your transaction history, newest first: ones you submitted and ones touching addresses
    you proved you own. Use `next_cursor` for stable paging while new transactions arrive."""
    f = await _history_filter(
        db, current.id, network, status_filter, direction, token, wallet_id, since, until
    )
    items, total, next_cursor = await history_service.list_history(
        db, current.id, f, paging.limit, paging.offset, cursor
    )
    return TransactionPage(
        items=items, total=total, limit=paging.limit, offset=paging.offset, next_cursor=next_cursor
    )


@router.get("/export", response_class=StreamingResponse)
async def export_transactions(
    current: Auth,
    db: DB,
    network: str | None = None,
    status_filter: Annotated[str | None, Query(alias="status", max_length=80)] = None,
    direction: Literal["incoming", "outgoing", "self"] | None = None,
    token: Annotated[str | None, Query(max_length=64)] = None,
    wallet_id: uuid.UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
):
    """CSV of your history (same filters, newest first, up to 5000 rows)."""
    await enforce(f"export:user:{current.id}", 10)
    f = await _history_filter(
        db, current.id, network, status_filter, direction, token, wallet_id, since, until
    )
    return StreamingResponse(
        history_service.export_csv(db, current.id, f),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="transactions.csv"'},
    )


@router.get("/hash/{tx_hash}", response_model=TransactionOut | ChainLookupOut)
async def by_hash(tx_hash: str, current: Auth, db: DB, network: Annotated[str, Query()]):
    """Your recorded transaction for this hash, or else a live read-only lookup on the chain."""
    await enforce(f"tx:user:{current.id}", get_settings().rate_limit_tx_per_window)
    net = await get_network(db, network)
    normalized = verification_service.normalize_tx_hash(net.family, tx_hash)
    tx = await transaction_service.find_visible_by_hash(db, current.id, net, normalized)
    if tx is not None:
        return await transaction_service.to_out(db, current.id, tx, detail=True)
    return await transaction_service.live_lookup(db, net, normalized)


@router.get("/{transaction_id}", response_model=TransactionOut)
async def get_transaction(transaction_id: uuid.UUID, current: Auth, db: DB):
    tx = await transaction_service.get_visible(db, current.id, transaction_id)
    return await transaction_service.to_out(db, current.id, tx, detail=True)
