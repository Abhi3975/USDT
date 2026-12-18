"""Live checks against real public testnets. Opt-in: RUN_LIVE=1 uv run pytest tests/test_live_testnets.py

Acceptance criterion (spec §11): "API result matches on-chain balance at the reported block".
Each balance read through the API is re-read independently, at the same block, from a different
provider than the one the API used.
"""

import os

import httpx
import pytest

from app.chains.abi import encode_address_arg
from app.chains.addresses import tron_address_to_bytes20
from tests.conftest import make_admin, signup

pytestmark = pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="set RUN_LIVE=1")

SEP_USDT = "0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0"
NILE_USDT = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
INDEPENDENT_SEPOLIA = ["https://sepolia.drpc.org", "https://ethereum-sepolia-rpc.publicnode.com"]


async def holder_with_balance() -> str:
    """Find a real Sepolia test-USDT holder from recent Transfer logs."""
    async with httpx.AsyncClient(timeout=15) as c:
        rpc = INDEPENDENT_SEPOLIA[1]
        head = int(
            (
                await c.post(
                    rpc, json={"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []}
                )
            ).json()["result"],
            16,
        )
        logs = (
            await c.post(
                rpc,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "eth_getLogs",
                    "params": [
                        {
                            "address": SEP_USDT,
                            "fromBlock": hex(head - 5000),
                            "toBlock": hex(head),
                            "topics": [
                                "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
                            ],
                        }
                    ],
                },
            )
        ).json()["result"]
    assert logs, "no recent transfers found"
    return "0x" + logs[-1]["topics"][2][-40:]


async def independent_evm_balance(holder: str, block: int, avoid_host: str) -> int:
    rpc = next(u for u in INDEPENDENT_SEPOLIA if avoid_host not in u)
    data = "0x70a08231" + encode_address_arg(bytes.fromhex(holder[2:]))
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(
            rpc,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_call",
                "params": [{"to": SEP_USDT, "data": data}, hex(block)],
            },
        )
    return int(r.json()["result"], 16)


async def test_live_registry_flow_and_balances(client, db):
    a = await signup(client, "live-admin@example.com")
    await make_admin(db, "live-admin@example.com")
    tokens = (await client.get("/api/v1/admin/tokens", headers=a["headers"])).json()
    ids = {t["contract_address"]: t["id"] for t in tokens}
    for contract in (SEP_USDT, NILE_USDT):
        r = await client.post(
            f"/api/v1/admin/tokens/{ids[contract]}/verify",
            headers=a["headers"],
            json={
                "verification_source": "Live test: decimals/symbol read on-chain; testnet faucet token",
                "expected_decimals": 6,
            },
        )
        assert r.status_code == 200, r.text
        assert (
            await client.post(f"/api/v1/admin/tokens/{ids[contract]}/enable", headers=a["headers"])
        ).status_code == 200

    holder = await holder_with_balance()
    for commitment in ("latest", "final"):
        r = await client.get(
            f"/api/v1/balances/ethereum-sepolia/{holder}",
            headers=a["headers"],
            params={"commitment": commitment, "refresh": True},
        )
        assert r.status_code == 200, r.text
        [b] = r.json()
        independent = await independent_evm_balance(holder, b["block_number"], b["provider"])
        print(
            f"\nSepolia {commitment}: {b['balance']} USDT at block {b['block_number']} via {b['provider']}; independent: {independent}"
        )
        assert int(b["balance_raw"]) == independent

    r = await client.get(
        f"/api/v1/balances/tron-nile/{NILE_USDT}",
        headers=a["headers"],
        params={"commitment": "final", "refresh": True},
    )
    assert r.status_code == 200, r.text
    [b] = r.json()
    async with httpx.AsyncClient(timeout=15) as c:  # same token, solidified state, independent call
        raw = (
            await c.post(
                "https://nile.trongrid.io/walletsolidity/triggerconstantcontract",
                json={
                    "owner_address": NILE_USDT,
                    "contract_address": NILE_USDT,
                    "function_selector": "balanceOf(address)",
                    "parameter": encode_address_arg(tron_address_to_bytes20(NILE_USDT)),
                    "visible": True,
                },
            )
        ).json()
    print(f"Nile final: {b['balance']} USDT at block {b['block_number']}")
    assert int(b["balance_raw"]) == int(raw["constant_result"][0], 16)

    health = (await client.get("/api/v1/admin/blockchain-status", headers=a["headers"])).json()
    for h in health:
        print(
            f"  {h['network']:17} {h['status']:9} head={h['head_block']} final={h['final_block']} "
            f"providers={h['providers_ok']}/{h['providers_total']}"
        )
    assert {h["network"]: h["status"] for h in health}["ethereum-sepolia"] in ("ok", "degraded")


# -- Phase 3: verification against real transactions ----------------------------------------------


async def recent_sepolia_transfer() -> dict:
    async with httpx.AsyncClient(timeout=15) as c:
        rpc = INDEPENDENT_SEPOLIA[1]

        async def call(method, params):
            r = await c.post(
                rpc, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            )
            return r.json()["result"]

        head = int(await call("eth_blockNumber", []), 16)
        logs = await call(
            "eth_getLogs",
            [
                {
                    "address": SEP_USDT,
                    "fromBlock": hex(head - 5000),
                    "toBlock": hex(head),
                    "topics": [
                        "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
                    ],
                }
            ],
        )
    assert logs, "no recent transfers found"
    return logs[0]  # oldest in range: likely finalized


async def recent_nile_transfer() -> dict:
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(
            f"https://nile.trongrid.io/v1/contracts/{NILE_USDT}/events",
            params={"event_name": "Transfer", "limit": 20, "only_confirmed": "true"},
        )
    data = r.json()["data"]
    assert data, "no recent Nile transfers"
    return data[-1]


async def _verify_row(db, network_key: str, tx_hash: str):
    """Record a hash with no submitting wallet and run the engine, like an indexer would."""
    import uuid

    from sqlalchemy import select

    from app.models import BlockchainNetwork, Transaction
    from app.models.enums import TxStatus
    from app.services import verification_service

    net = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.key == network_key))
    tx = Transaction(
        id=uuid.uuid4(), network_id=net.id, network=net, tx_hash=tx_hash, status=TxStatus.PENDING
    )
    db.add(tx)
    await db.commit()
    locked = await verification_service.lock_transaction(db, tx.id)
    return await verification_service.verify(db, locked)


async def test_live_verify_real_sepolia_transfer(client, db):
    from tests.conftest import enable_token

    await enable_token(db, SEP_USDT)
    log = await recent_sepolia_transfer()
    tx = await _verify_row(db, "ethereum-sepolia", log["transactionHash"])
    assert tx.status.value in ("CONFIRMED", "FINALIZED"), tx.failure_reason
    assert tx.block_number == int(log["blockNumber"], 16)
    assert tx.block_hash.lower() == log["blockHash"].lower()
    assert int(tx.amount_raw) == int(log["data"], 16)
    assert tx.to_address.lower() == "0x" + log["topics"][2][-40:]
    print(
        f"\nsepolia {log['transactionHash']} -> {tx.status.value}, block {tx.block_number}, "
        f"{tx.confirmations} confs, amount {tx.amount_raw}"
    )

    # The read-only lookup for a random user agrees.
    t = await signup(client)
    r = await client.get(
        f"/api/v1/transactions/hash/{log['transactionHash']}",
        headers=t["headers"],
        params={"network": "ethereum-sepolia"},
    )
    assert r.status_code == 200 and r.json()["mined"] and r.json()["approved_transfers"]


async def test_live_verify_real_nile_transfer(db):
    from tests.conftest import enable_token

    await enable_token(db, NILE_USDT)
    ev = await recent_nile_transfer()
    tx = await _verify_row(db, "tron-nile", ev["transaction_id"])
    assert tx.status.value == "FINALIZED", tx.failure_reason  # only_confirmed => solidified
    assert tx.block_number == ev["block_number"]
    assert int(tx.amount_raw) == int(ev["result"]["value"])
    print(
        f"\nnile {ev['transaction_id']} -> {tx.status.value}, block {tx.block_number}, "
        f"amount {tx.amount_raw}"
    )


async def test_live_unknown_hash_is_not_found(client, db):
    from tests.conftest import enable_token

    await enable_token(db, SEP_USDT)
    t = await signup(client)
    r = await client.get(
        "/api/v1/transactions/hash/0x" + "ab" * 32,
        headers=t["headers"],
        params={"network": "ethereum-sepolia"},
    )
    assert r.status_code == 200 and r.json()["found"] is False


# -- Phase 4: listeners and reconciliation against real chains ------------------------------------


async def _watch(db, client, network_key: str, address: str):
    """Mark a real holder's address as proven for a test user (tests can't sign for it)."""
    import uuid

    from sqlalchemy import select

    from app.core.security import utcnow
    from app.models import BlockchainNetwork, User, Wallet, WalletAddress
    from app.models.enums import AddressVerification, WalletStatus, WalletType

    t = await signup(client)
    user = await db.scalar(select(User).where(User.email == t["email"]))
    net = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.key == network_key))
    w = Wallet(
        id=uuid.uuid4(),
        user_id=user.id,
        wallet_type=WalletType.CONNECTED,
        status=WalletStatus.ACTIVE,
        addresses=[],
    )
    db.add(w)
    db.add(
        WalletAddress(
            wallet_id=w.id,
            network_id=net.id,
            address=address,
            verification_status=AddressVerification.VERIFIED,
            verification_method="live-test-fixture",
            verified_at=utcnow(),
        )
    )
    await db.commit()
    return t, net


async def _start_cursor(db, net, block: int):
    from app.chains.registry import get_adapter
    from app.models import IndexerCursor

    db.add(
        IndexerCursor(
            network_id=net.id,
            indexer_name="listener",
            last_block_number=block,
            last_block_hash=await get_adapter(net).block_hash_at(block),
        )
    )
    await db.commit()


async def test_live_listener_finds_real_sepolia_transfer(client, db):
    from app.chains.addresses import normalize_evm_address
    from app.services import indexer_service, reconciliation_service
    from tests.conftest import enable_token

    await enable_token(db, SEP_USDT)
    log = await recent_sepolia_transfer()
    block = int(log["blockNumber"], 16)
    recipient = normalize_evm_address("0x" + log["topics"][2][-40:])
    t, net = await _watch(db, client, "ethereum-sepolia", recipient)
    await _start_cursor(db, net, block - 5)

    for _ in range(10):
        r = await indexer_service.run_pass("ethereum-sepolia")
        assert r.action in ("scanned", "idle"), r
        if r.lag == 0:
            break
    print(f"\nsepolia listener scanned to {r.to_block}, head {r.head}, provider-adapted")
    items = (
        await client.get("/api/v1/transactions", headers=t["headers"], params={"limit": 100})
    ).json()["items"]
    mine = [i for i in items if i["tx_hash"] == log["transactionHash"].lower()]
    assert mine and mine[0]["status"] in ("CONFIRMED", "FINALIZED")
    assert mine[0]["direction"] in ("incoming", "self")
    print(f"found {len(items)} transfer(s) for {recipient}; target -> {mine[0]['status']}")

    first = await reconciliation_service.run_once()
    assert {o.result for o in first} == {"baseline"}
    second = await reconciliation_service.run_once()
    assert all(o.result in ("ok", "no_new_blocks", "indexer_behind") for o in second), second
    print("reconciliation:", [(o.result, o.to_block) for o in first + second])


async def test_live_listener_finds_real_nile_transfer(client, db):
    from app.chains.addresses import tron_address_from_bytes20
    from app.services import indexer_service
    from tests.conftest import enable_token

    await enable_token(db, NILE_USDT)
    ev = await recent_nile_transfer()
    block = ev["block_number"]
    recipient = tron_address_from_bytes20(bytes.fromhex(ev["result"]["to"][-40:]))
    t, net = await _watch(db, client, "tron-nile", recipient)
    await _start_cursor(db, net, block - 3)
    for _ in range(5):
        r = await indexer_service.run_pass("tron-nile")
        assert r.action in ("scanned", "idle"), r
        if r.to_block and r.to_block >= block:
            break
    items = (await client.get("/api/v1/transactions", headers=t["headers"])).json()["items"]
    mine = [i for i in items if i["tx_hash"] == ev["transaction_id"]]
    assert mine and mine[0]["status"] == "FINALIZED", items
    print(f"\nnile listener: {ev['transaction_id'][:16]}… block {block} -> {mine[0]['status']}")
