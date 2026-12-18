import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, status

from app.api.deps import DB, Auth, Ctx, Paging
from app.core.config import get_settings
from app.core.errors import not_found
from app.core.rate_limit import enforce
from app.models.enums import TxStatus
from app.schemas.common import Page
from app.schemas.transaction import (
    ChainLookupOut,
    PrepareOut,
    PrepareRequest,
    SubmitRequest,
    TransactionOut,
    VerifyRequest,
)
from app.services import transaction_service, verification_service
from app.services.network_service import get_network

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


@router.get("", response_model=Page[TransactionOut])
async def list_transactions(
    current: Auth,
    db: DB,
    paging: Paging,
    network: str | None = None,
    status_filter: Annotated[TxStatus | None, Query(alias="status")] = None,
):
    """Your transactions: ones you submitted and ones touching your wallets' addresses."""
    net = await get_network(db, network, require_enabled=False) if network else None
    rows, total = await transaction_service.list_visible(
        db, current.id, paging.limit, paging.offset, net, status_filter
    )
    items = [await transaction_service.to_out(db, current.id, t) for t in rows]
    return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)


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
