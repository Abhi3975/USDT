"""Transaction history: filters, stable keyset paging and CSV export.

What a user may see is exactly `transaction_service._visible_clause`: transactions they submitted,
plus ones whose decoded events touch an address they proved they own.
"""

import base64
import csv
import io
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import and_, exists, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import (
    BlockchainNetwork,
    TokenRegistry,
    Transaction,
    TransactionEvent,
    Wallet,
    WalletAddress,
)
from app.models.enums import AddressVerification, TxStatus, WalletStatus
from app.schemas.transaction import TransactionOut
from app.services.transaction_service import _visible_clause, to_out

Direction = Literal["incoming", "outgoing", "self"]
EXPORT_MAX_ROWS = 5000


@dataclass
class HistoryFilter:
    network: BlockchainNetwork | None = None
    statuses: list[TxStatus] | None = None
    direction: Direction | None = None
    token_contract: str | None = None
    wallet_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None


def parse_statuses(raw: str | None) -> list[TxStatus] | None:
    if not raw:
        return None
    try:
        return [TxStatus(s.strip().upper()) for s in raw.split(",") if s.strip()]
    except ValueError:
        allowed = ", ".join(s.value for s in TxStatus)
        raise AppError(
            "invalid_status", f"status must be a comma list of: {allowed}", 422
        ) from None


def encode_cursor(tx: Transaction) -> str:
    raw = json.dumps({"t": tx.created_at.isoformat(), "i": str(tx.id)}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        return datetime.fromisoformat(data["t"]), uuid.UUID(data["i"])
    except (ValueError, KeyError, TypeError):
        raise AppError("invalid_cursor", "The cursor is not valid", 422) from None


def _mine(user_id: uuid.UUID, wallet_id: uuid.UUID | None = None):
    q = (
        select(WalletAddress.network_id, WalletAddress.address)
        .join(Wallet)
        .where(
            Wallet.user_id == user_id,
            Wallet.status == WalletStatus.ACTIVE,
            WalletAddress.verification_status == AddressVerification.VERIFIED,
        )
    )
    return q.where(Wallet.id == wallet_id) if wallet_id else q


def _query(user_id: uuid.UUID, f: HistoryFilter):
    q = select(Transaction).where(_visible_clause(user_id))
    if f.network is not None:
        q = q.where(Transaction.network_id == f.network.id)
    if f.statuses:
        q = q.where(Transaction.status.in_(f.statuses))
    if f.token_contract:
        token_ids = select(TokenRegistry.id).where(
            func.lower(TokenRegistry.contract_address) == f.token_contract.lower()
        )
        q = q.where(Transaction.token_id.in_(token_ids))
    activity = func.coalesce(Transaction.block_timestamp, Transaction.created_at)
    if f.since:
        q = q.where(activity >= f.since)
    if f.until:
        q = q.where(activity < f.until)
    if f.direction:
        mine = _mine(user_id)
        sender = func.coalesce(Transaction.from_address, Transaction.expected_from_address)
        recipient = func.coalesce(Transaction.to_address, Transaction.expected_to_address)
        out_ = and_(sender.is_not(None), tuple_(Transaction.network_id, sender).in_(mine))
        in_ = and_(recipient.is_not(None), tuple_(Transaction.network_id, recipient).in_(mine))
        q = q.where(
            {"outgoing": and_(out_, ~in_), "incoming": and_(in_, ~out_), "self": and_(out_, in_)}[
                f.direction
            ]
        )
    if f.wallet_id:
        wallet_addrs = _mine(user_id, f.wallet_id)
        q = q.where(
            or_(
                Transaction.submitted_wallet_id == f.wallet_id,
                exists().where(
                    TransactionEvent.transaction_id == Transaction.id,
                    TransactionEvent.removed_at.is_(None),
                    or_(
                        tuple_(TransactionEvent.network_id, TransactionEvent.from_address).in_(
                            wallet_addrs
                        ),
                        tuple_(TransactionEvent.network_id, TransactionEvent.to_address).in_(
                            wallet_addrs
                        ),
                    ),
                ),
            )
        )
    return q


async def list_history(
    db: AsyncSession,
    user_id: uuid.UUID,
    f: HistoryFilter,
    limit: int,
    offset: int = 0,
    cursor: str | None = None,
) -> tuple[list[TransactionOut], int, str | None]:
    """Newest first. With `cursor` (from a previous page) paging is stable while rows arrive."""
    q = _query(user_id, f)
    total = await db.scalar(select(func.count()).select_from(q.subquery())) or 0
    if cursor:
        t, i = decode_cursor(cursor)
        q = q.where(tuple_(Transaction.created_at, Transaction.id) < tuple_(t, i))
        offset = 0
    rows = list(
        await db.scalars(
            q.order_by(Transaction.created_at.desc(), Transaction.id.desc())
            .limit(limit + 1)
            .offset(offset)
        )
    )
    more = len(rows) > limit
    rows = rows[:limit]
    cache: dict = {}
    items = [await to_out(db, user_id, tx, mine_cache=cache) for tx in rows]
    return items, total, encode_cursor(rows[-1]) if more and rows else None


_CSV_COLUMNS = [
    "time",
    "network",
    "tx_hash",
    "status",
    "direction",
    "token",
    "token_contract",
    "from_address",
    "to_address",
    "amount",
    "amount_raw",
    "block_number",
    "confirmations",
    "finalized_at",
    "failure_reason",
    "explorer_url",
]


def _cell(value) -> str:
    """Neutralise spreadsheet formulas (CSV injection): a leading = + - @ tab or CR."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


async def export_csv(db: AsyncSession, user_id: uuid.UUID, f: HistoryFilter) -> AsyncIterator[str]:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(_CSV_COLUMNS)
    yield buf.getvalue()
    cursor, sent = None, 0
    while sent < EXPORT_MAX_ROWS:
        items, _, cursor = await list_history(db, user_id, f, 500, cursor=cursor)
        for t in items:
            buf.seek(0)
            buf.truncate()
            writer.writerow(
                [
                    _cell(v)
                    for v in (
                        (t.block_time or t.created_at).isoformat(),
                        t.network,
                        t.tx_hash,
                        t.status.value,
                        t.direction,
                        t.token.symbol if t.token else None,
                        t.token.contract if t.token else None,
                        t.from_address,
                        t.to_address,
                        t.amount,
                        t.amount_raw,
                        t.block_number,
                        t.confirmations,
                        t.finalized_at.isoformat() if t.finalized_at else None,
                        t.failure_reason,
                        t.explorer_url,
                    )
                ]
            )
            yield buf.getvalue()
            sent += 1
            if sent >= EXPORT_MAX_ROWS:
                break
        if cursor is None:
            break
