"""reconciliation_worker logic (spec §6): compare indexed activity and balances with the chain.

For every proven address and approved token on an enabled network:

    chain delta   = final on-chain balance now  -  balance at the last snapshot
    indexed delta = incoming - outgoing amounts of non-removed indexed events in
                    (snapshot block, current final block]

Equal: the index is complete for that window; the snapshot moves forward.
Different: the window is replayed for that address (idempotent), transactions found are
verified, and the deltas are compared again. A difference that survives the replay becomes a
ReconciliationFinding for an administrator (for example a contract-level balance change with no
Transfer event, such as a token issuer's blacklist burn). Statuses are never changed here
without the verification engine.

Only final balances are compared, so reorgs above the finality line can't cause false alarms.
"""

import logging
from dataclasses import dataclass

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.registry import get_adapter
from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.models import (
    BalanceSnapshot,
    BlockchainNetwork,
    IndexerCursor,
    ReconciliationFinding,
    TokenRegistry,
    TransactionEvent,
)
from app.models.enums import ChainFamily
from app.services import audit, heartbeat_service, indexer_service
from app.services.verification_service import watched_addresses

log = logging.getLogger(__name__)

LOCK_KEY = 0x5553_4454  # "USDT": one reconciliation run at a time across processes


@dataclass
class Outcome:
    network: str
    token: str
    address: str
    result: str  # baseline / ok / repaired / mismatch / replay_too_large / indexer_behind / ...
    from_block: int | None = None
    to_block: int | None = None
    chain_delta: int | None = None
    indexed_delta: int | None = None


async def indexed_delta(
    db: AsyncSession, network_id, token_id, address: str, after: int, upto: int
) -> int:
    amount = TransactionEvent.amount_raw
    q = select(
        func.coalesce(func.sum(case((TransactionEvent.to_address == address, amount), else_=0)), 0)
        - func.coalesce(
            func.sum(case((TransactionEvent.from_address == address, amount), else_=0)), 0
        )
    ).where(
        TransactionEvent.network_id == network_id,
        TransactionEvent.token_id == token_id,
        TransactionEvent.removed_at.is_(None),
        TransactionEvent.block_number > after,
        TransactionEvent.block_number <= upto,
        or_(TransactionEvent.to_address == address, TransactionEvent.from_address == address),
    )
    return int(await db.scalar(q) or 0)


async def reconcile_one(network: BlockchainNetwork, token: TokenRegistry, address: str) -> Outcome:
    s = get_settings()
    out = Outcome(network.key, token.symbol, address, "ok")
    try:
        read = await get_adapter(network).token_balance(token.contract_address, address, "final")
    except (ChainUnavailableError, ChainCallError) as exc:
        out.result = f"chain_error: {str(exc)[:80]}"
        return out
    final_block, balance = read.block.number, read.raw
    out.to_block = final_block

    async with get_sessionmaker()() as db:
        cursor = await db.scalar(
            select(IndexerCursor.last_block_number).where(
                IndexerCursor.network_id == network.id,
                IndexerCursor.indexer_name == indexer_service.LISTENER,
            )
        )
        if cursor is None or cursor < final_block:
            out.result = "indexer_behind"
            return out
        snap = await db.get(BalanceSnapshot, (network.id, token.id, address))
        if snap is None:
            db.add(
                BalanceSnapshot(
                    network_id=network.id,
                    token_id=token.id,
                    address=address,
                    block_number=final_block,
                    balance_raw=balance,
                )
            )
            await db.commit()
            out.result = "baseline"
            return out
        if final_block <= snap.block_number:
            out.result = "no_new_blocks"
            return out
        start = snap.block_number
        out.from_block = start + 1
        out.chain_delta = balance - int(snap.balance_raw)
        out.indexed_delta = await indexed_delta(
            db, network.id, token.id, address, start, final_block
        )
        if out.chain_delta == out.indexed_delta:
            snap.block_number, snap.balance_raw = final_block, balance
            await db.commit()
            return out

    # Mismatch: replay the window for this address, then compare again.
    span = final_block - start
    limit = (
        s.reconcile_max_replay_blocks_evm
        if network.family == ChainFamily.EVM
        else s.reconcile_max_replay_blocks_tron
    )
    kind = "replay_too_large"
    details: dict = {"span": span, "limit": limit}
    if span <= limit:
        try:
            rep = await indexer_service.replay(
                network.key, start + 1, final_block, {address}, discovered_by="replay"
            )
        except (ChainUnavailableError, ChainCallError) as exc:
            out.result = f"chain_error: {str(exc)[:80]}"
            return out
        if rep.deferred:
            out.result = "deferred"  # some verification couldn't run; try again next cycle
            return out
        details = {"replayed_transfers": rep.transfers, "new_transactions": rep.new_transactions}
        kind = "unexplained"

    async with get_sessionmaker()() as db:
        out.indexed_delta = await indexed_delta(
            db, network.id, token.id, address, start, final_block
        )
        snap = await db.get(BalanceSnapshot, (network.id, token.id, address))
        assert snap is not None
        if out.chain_delta == out.indexed_delta:
            out.result = "repaired"
            audit.record(
                db,
                "reconciliation.repaired",
                target_type="address",
                target_id=address,
                network=network.key,
                token=token.contract_address,
                from_block=start + 1,
                to_block=final_block,
                **details,
            )
        else:
            out.result = "mismatch" if kind == "unexplained" else kind
            finding = ReconciliationFinding(
                network_id=network.id,
                token_id=token.id,
                address=address,
                from_block=start + 1,
                to_block=final_block,
                chain_delta_raw=out.chain_delta,
                indexed_delta_raw=out.indexed_delta,
                kind=kind,
                status="open",
                details=details,
            )
            db.add(finding)
            await db.flush()
            audit.record(
                db,
                "reconciliation.mismatch",
                target_type="reconciliation_finding",
                target_id=finding.id,
                network=network.key,
                address=address,
                chain_delta=str(out.chain_delta),
                indexed_delta=str(out.indexed_delta),
                kind=kind,
            )
            log.warning(
                "reconciliation mismatch %s %s %s: chain %s indexed %s",
                network.key,
                token.symbol,
                address,
                out.chain_delta,
                out.indexed_delta,
            )
        # Move on either way, so one finding isn't reported again every cycle.
        snap.block_number, snap.balance_raw = final_block, balance
        await db.commit()
    return out


async def run_once() -> list[Outcome]:
    """One reconciliation cycle over every proven address. Returns [] if another run holds it."""
    async with get_sessionmaker()() as lock_db:
        got = await lock_db.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY})
        if not got:
            return []
        try:
            async with get_sessionmaker()() as db:
                networks = list(
                    await db.scalars(
                        select(BlockchainNetwork).where(BlockchainNetwork.enabled.is_(True))
                    )
                )
                work = []
                for network in networks:
                    tokens = list(
                        await db.scalars(
                            select(TokenRegistry).where(
                                TokenRegistry.network_id == network.id,
                                TokenRegistry.enabled.is_(True),
                            )
                        )
                    )
                    for address in sorted(await watched_addresses(db, network.id)):
                        work += [(network, t, address) for t in tokens]
            outcomes = [await reconcile_one(n, t, a) for n, t, a in work]
            counts: dict[str, int] = {}
            for o in outcomes:
                key = o.result.split(":")[0]
                counts[key] = counts.get(key, 0) + 1
            await heartbeat_service.beat("reconciliation", counts)
            return outcomes
        finally:
            await lock_db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            await lock_db.commit()
