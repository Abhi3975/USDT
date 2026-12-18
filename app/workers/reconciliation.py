"""reconciliation_worker: periodically compare indexed activity and balances with the chain.

uv run python -m app.workers.reconciliation          # every RECONCILE_INTERVAL_SECONDS
uv run python -m app.workers.reconciliation --once
"""

import argparse
import asyncio
import logging
import signal
from collections import Counter

from app.core.config import get_settings
from app.db.session import dispose_engine
from app.services.reconciliation_service import run_once

log = logging.getLogger("reconciliation_worker")


async def run_forever() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    while not stop.is_set():
        try:
            outcomes = await run_once()
            log.info("cycle: %s", dict(Counter(o.result.split(":")[0] for o in outcomes)))
        except Exception:
            log.exception("reconciliation cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=get_settings().reconcile_interval_seconds)
        except TimeoutError:
            pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="app.workers.reconciliation")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    async def go() -> None:
        from app.chains.registry import close_adapters

        try:
            if args.once:
                for o in await run_once():
                    print(o)
            else:
                await run_forever()
        finally:
            await close_adapters()
            await dispose_engine()

    asyncio.run(go())


if __name__ == "__main__":
    main()
