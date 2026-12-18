"""Chain listeners: scan blocks for approved-token transfers that touch proven addresses.

Per network, one pass:
  1. lock the cursor row (FOR UPDATE SKIP LOCKED: one listener per network, any number running)
  2. if the block at the cursor no longer has the stored hash -> reorg: find the newest stored
     block that still matches, roll everything above it back, move the cursor there
  3. scan (cursor, min(head, cursor + N)]; record each transaction found (idempotent on
     network + hash; events on network + hash + log index), store block hashes, advance cursor,
     all in one database transaction
  4. hand the transactions to the verification engine, which reads receipts and decides status

The listener never decides that a payment succeeded. It only finds candidates; the
verification engine checks every one against the chain.
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.registry import get_adapter
from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.chains.types import ChainAdapter, FoundTransfer
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import get_sessionmaker
from app.models import (
    BlockchainNetwork,
    IndexerBlock,
    IndexerCursor,
    TokenRegistry,
    Transaction,
    TransactionEvent,
    TransactionStatusHistory,
)
from app.models.enums import ChainFamily, TxStatus
from app.services import audit, heartbeat_service, verification_service
from app.services.verification_service import _transition, now_utc, watched_addresses

log = logging.getLogger(__name__)

LISTENER = "listener"


@dataclass
class PassResult:
    network: str
    action: str  # started / scanned / idle / reorg / locked / error / discarded
    from_block: int | None = None
    to_block: int | None = None
    head: int | None = None
    transfers: int = 0
    new_transactions: int = 0
    verified: int = 0
    deferred: int = 0
    reorg_depth: int | None = None
    error: str | None = None
    tx_ids: list[uuid.UUID] = field(default_factory=list, repr=False)

    @property
    def lag(self) -> int | None:
        if self.head is None or self.to_block is None:
            return None
        return max(0, self.head - self.to_block)


async def approved_contracts(db: AsyncSession, network: BlockchainNetwork) -> list[str]:
    rows = await db.scalars(
        select(TokenRegistry.contract_address).where(
            TokenRegistry.network_id == network.id, TokenRegistry.enabled.is_(True)
        )
    )
    return sorted(rows)


async def record_found(
    db: AsyncSession, network: BlockchainNetwork, found: list[FoundTransfer], discovered_by: str
) -> tuple[list[uuid.UUID], int]:
    """Create a PENDING row per new hash (idempotent). Returns (ids to verify, new count)."""
    by_hash: dict[str, FoundTransfer] = {}
    for f in found:
        by_hash.setdefault(f.tx_hash, f)
    ids: list[uuid.UUID] = []
    new = 0
    now = now_utc()
    for tx_hash, f in sorted(by_hash.items()):
        stmt = (
            pg_insert(Transaction)
            .values(
                id=uuid.uuid4(),
                network_id=network.id,
                tx_hash=tx_hash,
                status=TxStatus.PENDING,
                confirmations=0,
                first_seen_at=now,
                discovered_by=discovered_by,
            )
            .on_conflict_do_nothing(constraint="uq_transactions_network_hash")
            .returning(Transaction.id)
        )
        new_id = (await db.execute(stmt)).scalar()
        if new_id is not None:
            new += 1
            db.add(
                TransactionStatusHistory(
                    transaction_id=new_id,
                    from_status=None,
                    to_status=TxStatus.PENDING,
                    reason=f"detected by {discovered_by} in block {f.block_number}",
                    block_number=f.block_number,
                )
            )
            ids.append(new_id)
            continue
        row = (
            await db.execute(
                select(Transaction.id, Transaction.status, Transaction.block_hash).where(
                    Transaction.network_id == network.id, Transaction.tx_hash == tx_hash
                )
            )
        ).one()
        settled = row.status == TxStatus.FINALIZED or (
            row.status == TxStatus.CONFIRMED and row.block_hash == f.block_hash
        )
        if not settled:  # e.g. DROPPED that was mined after all, or seen in a new block
            ids.append(row.id)
    return ids, new


async def verify_ids(ids: list[uuid.UUID]) -> tuple[int, int]:
    verified = deferred = 0
    for tx_id in ids:
        async with get_sessionmaker()() as db:
            tx = await verification_service.lock_transaction(db, tx_id, skip_locked=True)
            if tx is None:
                continue
            try:
                await verification_service.verify(db, tx)
                verified += 1
            except AppError:
                deferred += 1  # the verification worker retries
    return verified, deferred


async def find_ancestor(
    db: AsyncSession, adapter: ChainAdapter, network: BlockchainNetwork, cursor: IndexerCursor
) -> tuple[int, str | None]:
    """Newest stored block whose hash the chain still agrees with."""
    floor = max(0, cursor.last_block_number - get_settings().max_reorg_depth)
    stored = await db.execute(
        select(IndexerBlock.block_number, IndexerBlock.block_hash)
        .where(
            IndexerBlock.network_id == network.id,
            IndexerBlock.indexer_name == cursor.indexer_name,
            IndexerBlock.block_number < cursor.last_block_number,
            IndexerBlock.block_number >= floor,
        )
        .order_by(IndexerBlock.block_number.desc())
    )
    for number, block_hash in stored:
        if await adapter.block_hash_at(number) == block_hash:
            return number, block_hash
    return floor, await adapter.block_hash_at(floor)


async def rollback(
    db: AsyncSession,
    network: BlockchainNetwork,
    cursor: IndexerCursor,
    ancestor: int,
    ancestor_hash: str | None,
) -> int:
    """Undo everything above `ancestor`: events removed, statuses back to PENDING."""
    now = now_utc()
    depth = cursor.last_block_number - ancestor
    await db.execute(
        update(TransactionEvent)
        .where(
            TransactionEvent.network_id == network.id,
            TransactionEvent.block_number > ancestor,
            TransactionEvent.removed_at.is_(None),
        )
        .values(removed_at=now)
    )
    txs = await db.scalars(
        select(Transaction)
        .where(Transaction.network_id == network.id, Transaction.block_number > ancestor)
        .with_for_update(of=Transaction)
    )
    moved = []
    for tx in txs:
        if tx.status == TxStatus.FINALIZED:
            # Deeper than finality: a chain-level incident. Flag it loudly; never rewrite silently.
            log.error(
                "finality violation: %s %s in block %s", network.key, tx.tx_hash, tx.block_number
            )
            audit.record(
                db,
                "indexer.finality_violation",
                target_type="transaction",
                target_id=tx.id,
                network=network.key,
                tx_hash=tx.tx_hash,
                block_number=tx.block_number,
                ancestor=ancestor,
            )
            continue
        tx.block_number = tx.block_hash = tx.block_timestamp = None
        tx.confirmations = 0
        tx.finalized_at = None
        tx.failure_reason = None
        tx.last_checked_at = None  # re-verify first
        _transition(db, tx, TxStatus.PENDING, f"reorg: rolled back to block {ancestor}")
        moved.append(tx.tx_hash)
    await db.execute(
        delete(IndexerBlock).where(
            IndexerBlock.network_id == network.id,
            IndexerBlock.indexer_name == cursor.indexer_name,
            IndexerBlock.block_number > ancestor,
        )
    )
    audit.record(
        db,
        "indexer.reorg",
        target_type="network",
        target_id=network.id,
        network=network.key,
        from_block=cursor.last_block_number,
        ancestor=ancestor,
        depth=depth,
        transactions=moved[:50],
    )
    log.warning(
        "reorg on %s: rolled back %d blocks to %d (%d txs)",
        network.key,
        depth,
        ancestor,
        len(moved),
    )
    cursor.last_block_number = ancestor
    cursor.last_block_hash = ancestor_hash
    return depth


async def _store_hashes(db, network, name, hashes: dict[int, str]) -> None:
    for number, block_hash in hashes.items():
        stmt = pg_insert(IndexerBlock).values(
            network_id=network.id, indexer_name=name, block_number=number, block_hash=block_hash
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["network_id", "indexer_name", "block_number"],
                set_={"block_hash": stmt.excluded.block_hash},
            )
        )


async def run_pass(network_key: str) -> PassResult:
    res = await _run_pass(network_key)
    if res.action not in ("locked", "disabled"):
        await heartbeat_service.beat(
            f"listener:{network_key}",
            {
                "action": res.action,
                "head": res.head,
                "cursor": res.to_block,
                "lag": res.lag,
                "transfers": res.transfers,
                "error": res.error,
                "reorg_depth": res.reorg_depth,
            },
        )
    return res


async def _run_pass(network_key: str) -> PassResult:
    s = get_settings()
    res = PassResult(network_key, "idle")
    async with get_sessionmaker()() as db:
        network = await db.scalar(
            select(BlockchainNetwork).where(BlockchainNetwork.key == network_key)
        )
        if network is None or not network.enabled:
            res.action = "disabled"
            return res
        await db.execute(
            pg_insert(IndexerCursor)
            .values(network_id=network.id, indexer_name=LISTENER, last_block_number=-1)
            .on_conflict_do_nothing()
        )
        await db.commit()
        cursor = await db.scalar(
            select(IndexerCursor)
            .where(IndexerCursor.network_id == network.id, IndexerCursor.indexer_name == LISTENER)
            .with_for_update(skip_locked=True)
        )
        if cursor is None:
            res.action = "locked"  # another listener process holds this network
            return res
        adapter = get_adapter(network)
        try:
            head = await adapter.head()
            res.head = head.number
            if cursor.last_block_number < 0:
                start = max(0, head.number - s.listener_start_lookback_blocks)
                cursor.last_block_number = start
                cursor.last_block_hash = await adapter.block_hash_at(start)
                if cursor.last_block_hash:
                    await _store_hashes(db, network, LISTENER, {start: cursor.last_block_hash})
                await db.commit()
                res.action, res.to_block = "started", start
                return res

            if cursor.last_block_hash:
                current = await adapter.block_hash_at(cursor.last_block_number)
                if current != cursor.last_block_hash:
                    ancestor, ancestor_hash = await find_ancestor(db, adapter, network, cursor)
                    res.reorg_depth = await rollback(db, network, cursor, ancestor, ancestor_hash)
                    await db.commit()
                    res.action, res.to_block = "reorg", ancestor
                    return res

            if cursor.last_block_number >= head.number:
                res.to_block = cursor.last_block_number
                await db.commit()
                return res

            per_pass = (
                s.evm_blocks_per_pass
                if network.family == ChainFamily.EVM
                else s.tron_blocks_per_pass
            )
            start, stop = (
                cursor.last_block_number + 1,
                min(head.number, cursor.last_block_number + per_pass),
            )
            contracts = await approved_contracts(db, network)
            watched = await watched_addresses(db, network.id)
            result = await adapter.scan(start, stop, contracts, watched, cursor.last_block_hash)
            res.from_block = start
            if result.end.number <= cursor.last_block_number:
                res.action, res.to_block = "discarded", cursor.last_block_number
                await db.commit()
                return res
            # The cursor block must still be canonical, or the scan may have skipped content.
            if cursor.last_block_hash and (
                await adapter.block_hash_at(cursor.last_block_number) != cursor.last_block_hash
            ):
                res.action, res.to_block = "discarded", cursor.last_block_number
                await db.commit()
                return res

            res.tx_ids, res.new_transactions = await record_found(
                db, network, result.transfers, LISTENER
            )
            res.transfers = len(result.transfers)
            await _store_hashes(db, network, LISTENER, result.block_hashes)
            cursor.last_block_number = result.end.number
            cursor.last_block_hash = result.end.hash
            await db.execute(
                delete(IndexerBlock).where(
                    IndexerBlock.network_id == network.id,
                    IndexerBlock.indexer_name == LISTENER,
                    IndexerBlock.block_number < result.end.number - s.indexer_keep_blocks,
                )
            )
            await db.commit()
            res.action, res.to_block = "scanned", result.end.number
        except (ChainUnavailableError, ChainCallError) as exc:
            await db.rollback()
            res.action, res.error = "error", str(exc)[:300]
            return res
    res.verified, res.deferred = await verify_ids(res.tx_ids)
    return res


async def replay(
    network_key: str,
    from_block: int,
    to_block: int,
    watched: set[str] | None = None,
    discovered_by: str = "replay",
) -> PassResult:
    """Re-scan a past range (idempotent). Doesn't move the cursor. Used by reconciliation/admin."""
    s = get_settings()
    res = PassResult(network_key, "replayed", from_block=from_block, to_block=to_block)
    async with get_sessionmaker()() as db:
        network = await db.scalar(
            select(BlockchainNetwork).where(BlockchainNetwork.key == network_key)
        )
        if network is None:
            raise AppError("not_found", "Network not found", 404)
        contracts = await approved_contracts(db, network)
        if watched is None:
            watched = await watched_addresses(db, network.id)
    adapter = get_adapter(network)
    step = s.evm_blocks_per_pass if network.family == ChainFamily.EVM else s.tron_blocks_per_pass
    for a in range(from_block, to_block + 1, step):
        b = min(to_block, a + step - 1)
        result = await adapter.scan(a, b, contracts, watched, None)
        async with get_sessionmaker()() as db:
            ids, new = await record_found(db, network, result.transfers, discovered_by)
            await db.commit()
        res.tx_ids += ids
        res.new_transactions += new
        res.transfers += len(result.transfers)
    res.verified, res.deferred = await verify_ids(res.tx_ids)
    return res
