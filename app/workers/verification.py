"""verification_worker: keeps re-checking unsettled transactions until they settle.

    uv run python -m app.workers.verification            # loop forever
    uv run python -m app.workers.verification --once     # one pass (cron / tests)

Safe to run several copies: each transaction is claimed with SELECT ... FOR UPDATE SKIP LOCKED.
"""

import argparse
import asyncio
import logging
import signal
from datetime import timedelta

from sqlalchemy import and_, or_, select

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import dispose_engine, get_sessionmaker
from app.models import Transaction
from app.models.enums import TxStatus
from app.services import heartbeat_service, verification_service
from app.services.verification_service import _transition, now_utc

log = logging.getLogger("verification_worker")


async def expire_intents() -> int:
    """Prepared transfers never submitted before they expired become DROPPED."""
    async with get_sessionmaker()() as db:
        rows = list(
            await db.scalars(
                select(Transaction)
                .where(
                    Transaction.status == TxStatus.CREATED,
                    Transaction.intent_expires_at < now_utc(),
                )
                .with_for_update(of=Transaction, skip_locked=True)
                .limit(200)
            )
        )
        for tx in rows:
            _transition(
                db, tx, TxStatus.DROPPED, "prepared transfer expired without being submitted"
            )
        await db.commit()
        return len(rows)


async def run_once(batch: int = 50) -> dict[str, int]:
    interval = timedelta(seconds=get_settings().verify_interval_seconds)
    due = now_utc() - interval
    async with get_sessionmaker()() as db:
        ids = list(
            await db.scalars(
                select(Transaction.id)
                .where(
                    Transaction.tx_hash.is_not(None),
                    or_(
                        Transaction.status.in_([TxStatus.PENDING, TxStatus.CONFIRMED]),
                        # failed in a block that is not final yet: a reorg could still change it
                        and_(
                            Transaction.status == TxStatus.FAILED,
                            Transaction.finalized_at.is_(None),
                            Transaction.block_number.is_not(None),
                        ),
                    ),
                    or_(Transaction.last_checked_at.is_(None), Transaction.last_checked_at < due),
                )
                .order_by(Transaction.last_checked_at.asc().nulls_first())
                .limit(batch)
            )
        )
    stats = {"checked": 0, "unavailable": 0, "expired_intents": await expire_intents()}
    for tx_id in ids:
        async with get_sessionmaker()() as db:
            tx = await verification_service.lock_transaction(db, tx_id, skip_locked=True)
            if tx is None:
                continue  # another worker has it
            try:
                await verification_service.verify(db, tx)
                stats["checked"] += 1
            except AppError as exc:
                stats["unavailable"] += 1
                log.warning("verify %s deferred: %s", tx_id, exc.message)
            except Exception:
                log.exception("verify %s crashed", tx_id)
    await heartbeat_service.beat("verification", stats)
    return stats


async def run_forever(pause: float = 3.0) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log.info("verification worker started")
    while not stop.is_set():
        try:
            stats = await run_once()
            if stats["checked"] or stats["unavailable"] or stats["expired_intents"]:
                log.info("pass: %s", stats)
        except Exception:
            log.exception("worker pass failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=pause)
        except TimeoutError:
            pass
    log.info("verification worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="app.workers.verification")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    async def go() -> None:
        try:
            if args.once:
                print(await run_once())
            else:
                await run_forever()
        finally:
            from app.chains.registry import close_adapters

            await close_adapters()
            await dispose_engine()

    asyncio.run(go())


if __name__ == "__main__":
    main()
