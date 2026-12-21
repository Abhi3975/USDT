"""Acceptance suite (spec §11) against real public testnets.

    RUN_ACCEPTANCE=1 uv run pytest tests/acceptance -v
    uv run python scripts/acceptance_report.py      # runs it and writes docs/acceptance-report.md

Each test is run once per supported network. Facts worth showing a reviewer (hashes, blocks,
amounts) are recorded with the `evidence` fixture and end up in the report.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from tests.acceptance.chains import NILE_USDT, PROBES, SEP_USDT
from tests.conftest import enable_token, signup

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_ACCEPTANCE") != "1", reason="set RUN_ACCEPTANCE=1"
)

ROOT = Path(__file__).resolve().parents[2]
CLIENT = ROOT / "clients" / "typescript"
EVIDENCE_FILE = Path(
    os.environ.get("ACCEPTANCE_EVIDENCE", ROOT / "build" / "acceptance-evidence.json")
)

NETS = {
    "ethereum-sepolia": {
        "family": "evm",
        "token": SEP_USDT,
        "rpc": "https://ethereum-sepolia-rpc.publicnode.com",
    },
    "tron-nile": {"family": "tron", "token": NILE_USDT, "rpc": "https://nile.trongrid.io"},
}

_EVIDENCE: list[dict] = []
_CACHE: dict[tuple, object] = {}


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_ACCEPTANCE") == "1" and not (
        shutil.which("node") and (CLIENT / "node_modules").is_dir()
    ):
        raise pytest.UsageError("acceptance needs node and `npm install` in clients/typescript")


def pytest_sessionfinish(session, exitstatus):
    if _EVIDENCE:
        EVIDENCE_FILE.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE_FILE.write_text(json.dumps(_EVIDENCE, indent=2, default=str) + "\n")


@pytest.fixture(params=list(NETS))
def net(request) -> str:
    return request.param


@pytest.fixture
def probe(net):
    return PROBES[net]()


@pytest.fixture
def evidence(request):
    def record(**facts):
        _EVIDENCE.append({"test": request.node.nodeid, **facts})

    return record


async def cached(key: tuple, fn):
    """Chain searches are slow (TRON public nodes especially); reuse results within a session."""
    if key not in _CACHE:
        _CACHE[key] = await fn()
    return _CACHE[key]


def node(cmd: dict) -> dict:
    """Run the mobile reference client (clients/typescript) for one wallet operation."""
    r = subprocess.run(
        [
            shutil.which("node") or "node",
            "--experimental-strip-types",
            "--no-warnings",
            "test/acceptance-helper.ts",
        ],
        cwd=CLIENT,
        input=json.dumps(cmd),
        capture_output=True,
        text=True,
        timeout=180,
    )
    out = json.loads(r.stdout or "{}")
    if r.returncode != 0 or "error" in out:
        raise RuntimeError(f"client {cmd['cmd']} failed: {out.get('error') or r.stderr[-500:]}")
    return out


async def anode(cmd: dict) -> dict:
    return await asyncio.to_thread(node, cmd)


async def prove_wallet(client, net: str, phrase: str, headers: dict | None = None):
    """Sign up (unless headers given) and prove ownership of the phrase's address on `net`."""
    family = NETS[net]["family"]
    if headers is None:
        headers = (await signup(client))["headers"]
    address = (await anode({"cmd": "address", "phrase": phrase, "family": family}))["address"]
    ch = (
        await client.post(
            "/api/v1/wallets/connect",
            headers=headers,
            json={"network": net, "address": address, "wallet_type": "created", "provider": "wdk"},
        )
    ).json()
    sig = (
        await anode({"cmd": "sign", "phrase": phrase, "family": family, "message": ch["message"]})
    )["signature"]
    r = await client.post(
        "/api/v1/wallets/verify-ownership",
        headers=headers,
        json={"challenge_id": ch["challenge_id"], "signature": sig},
    )
    assert r.status_code == 200, r.text
    return headers, r.json()["id"], address


async def watch(db, client, net: str, address: str):
    """Give a test user a VERIFIED address it cannot sign for (a real third-party holder).

    Only for observing existing chain activity; everything else in the suite proves ownership
    for real with prove_wallet().
    """
    from tests.test_live_testnets import _watch

    t, _ = await _watch(db, client, net, address)
    from app.models import User, Wallet

    user = await db.scalar(select(User).where(User.email == t["email"]))
    wid = await db.scalar(select(Wallet.id).where(Wallet.user_id == user.id))
    return t["headers"], str(wid)


async def enable(db, net: str):
    await enable_token(db, NETS[net]["token"])


def funded_phrase() -> str | None:
    f = CLIENT / "demo.seed"
    return f.read_text().strip() if f.exists() else None


async def native_balance(net: str, address: str) -> int:
    import httpx

    async with httpx.AsyncClient(timeout=20) as c:
        if NETS[net]["family"] == "evm":
            r = await c.post(
                NETS[net]["rpc"],
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "eth_getBalance",
                    "params": [address, "latest"],
                },
            )
            return int(r.json()["result"], 16)
        r = await c.post(
            NETS[net]["rpc"] + "/wallet/getaccount", json={"address": address, "visible": True}
        )
        return int(r.json().get("balance", 0))


def new_key() -> str:
    return str(uuid.uuid4())
