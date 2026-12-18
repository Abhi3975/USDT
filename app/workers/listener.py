"""Chain listeners (spec §6: ethereum_listener, tron_listener, bnb_listener).

    uv run python -m app.workers.listener                       # every enabled network
    uv run python -m app.workers.listener --network tron-nile   # just one
    uv run python -m app.workers.listener --once                # one pass each (cron / tests)

Block-range polling is the source of truth and resumes from the persisted cursor after any
restart or outage. On EVM networks a WebSocket `newHeads` subscription, when configured, only
wakes the poller early: nothing received over it is trusted as data.
"""

import argparse
import asyncio
import json
import logging
import signal

from sqlalchemy import select

from app.core.config import get_settings, ws_url_for
from app.db.session import dispose_engine, get_sessionmaker
from app.models import BlockchainNetwork
from app.models.enums import ChainFamily
from app.services.indexer_service import run_pass

log = logging.getLogger("listener")


async def enabled_networks(only: str | None = None) -> list[tuple[str, ChainFamily]]:
    async with get_sessionmaker()() as db:
        q = select(BlockchainNetwork.key, BlockchainNetwork.family).where(
            BlockchainNetwork.enabled.is_(True)
        )
        if only:
            q = q.where(BlockchainNetwork.key == only)
        return [(k, f) for k, f in (await db.execute(q)).all()]


async def ws_wakeup(network: str, url: str, wake: asyncio.Event, stop: asyncio.Event) -> None:
    import ssl

    import certifi
    import websockets

    tls = ssl.create_default_context(cafile=certifi.where()) if url.startswith("wss://") else None
    backoff = 1.0
    while not stop.is_set():
        try:
            async with websockets.connect(
                url, open_timeout=10, ping_interval=20, max_size=2**20, ssl=tls
            ) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "eth_subscribe",
                            "params": ["newHeads"],
                        }
                    )
                )
                ack = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if "result" not in ack:
                    raise RuntimeError(f"subscribe refused: {str(ack.get('error'))[:120]}")
                log.info("%s: newHeads subscription active", network)
                backoff = 1.0
                async for _ in ws:
                    wake.set()
                    if stop.is_set():
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # any failure just falls back to polling
            log.info(
                "%s: websocket unavailable (%s); polling only, retry in %.0fs",
                network,
                type(exc).__name__,
                backoff,
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=backoff)
        except TimeoutError:
            pass
        backoff = min(backoff * 2, 60.0)


async def network_loop(network: str, family: ChainFamily, stop: asyncio.Event) -> None:
    s = get_settings()
    wake = asyncio.Event()
    ws_task = None
    url = ws_url_for(s, network) if family == ChainFamily.EVM else None
    if url:
        ws_task = asyncio.create_task(ws_wakeup(network, url, wake, stop))
    failures = 0
    try:
        while not stop.is_set():
            res = await run_pass(network)
            if res.action not in ("idle", "locked"):
                log.info(
                    "%s: %s %s-%s head=%s lag=%s transfers=%d new=%d verified=%d%s",
                    network,
                    res.action,
                    res.from_block,
                    res.to_block,
                    res.head,
                    res.lag,
                    res.transfers,
                    res.new_transactions,
                    res.verified,
                    f" error={res.error}" if res.error else "",
                )
            failures = failures + 1 if res.action == "error" else 0
            behind = res.action in ("scanned", "started", "reorg") and (res.lag or 0) > 0
            if behind:
                continue  # catch up without waiting
            delay = min(s.listener_poll_seconds * (2 ** min(failures, 4)), 120)
            wake.clear()
            try:
                await asyncio.wait_for(_first(stop, wake), timeout=delay)
            except TimeoutError:
                pass
    finally:
        if ws_task:
            ws_task.cancel()


async def _first(*events: asyncio.Event) -> None:
    waiters = [asyncio.create_task(e.wait()) for e in events]
    try:
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waiters:
            w.cancel()


async def run_once(only: str | None = None) -> list:
    return [await run_pass(key) for key, _ in await enabled_networks(only)]


async def run_forever(only: str | None = None) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    nets = await enabled_networks(only)
    log.info("listeners starting for %s", ", ".join(k for k, _ in nets) or "nothing")
    await asyncio.gather(*(network_loop(k, f, stop) for k, f in nets))
    log.info("listeners stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="app.workers.listener")
    parser.add_argument("--network")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    async def go() -> None:
        from app.chains.registry import close_adapters

        try:
            if args.once:
                for r in await run_once(args.network):
                    print(r)
            else:
                await run_forever(args.network)
        finally:
            await close_adapters()
            await dispose_engine()

    asyncio.run(go())


if __name__ == "__main__":
    main()
