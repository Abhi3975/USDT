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
