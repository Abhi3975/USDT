"""monitor: evaluates alert rules every MONITOR_INTERVAL_SECONDS and keeps system_alerts current.

uv run python -m app.workers.monitor          # loop
uv run python -m app.workers.monitor --once
"""

import argparse
import asyncio
import logging
import signal

from app.core.config import get_settings
from app.db.session import dispose_engine, get_sessionmaker
from app.services import heartbeat_service, monitoring_service

log = logging.getLogger("monitor")


async def run_once() -> tuple[int, int, int]:
    async with get_sessionmaker()() as db:
        active, opened, resolved = await monitoring_service.run_once(db)
    await heartbeat_service.beat(
        "monitor", {"active": active, "opened": opened, "resolved": resolved}
    )
    return active, opened, resolved


async def run_forever() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    while not stop.is_set():
        try:
            active, opened, resolved = await run_once()
            if opened or resolved:
                log.info("alerts: %d active (%d opened, %d resolved)", active, opened, resolved)
        except Exception:
            log.exception("monitor pass failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=get_settings().monitor_interval_seconds)
        except TimeoutError:
            pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="app.workers.monitor")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    async def go() -> None:
        from app.chains.registry import close_adapters

        try:
            if args.once:
                print(await run_once())
            else:
                await run_forever()
        finally:
            await close_adapters()
            await dispose_engine()

    asyncio.run(go())


if __name__ == "__main__":
    main()
