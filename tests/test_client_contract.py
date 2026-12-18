"""Contract between the backend and the mobile reference client.

Real /transactions/prepare responses are run through the reference client's pre-sign checks
(clients/typescript/src/checks.ts) with Node. If the backend changes the shape or encoding of an
unsigned transaction, this fails, so the change cannot ship unnoticed. Skipped when Node or the
client's node_modules are missing.

WRITE_CLIENT_FIXTURES=1 also refreshes the copies the client's own test suite uses.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from eth_account import Account

from tests.test_transactions import NILE_USDT, SEP, SEP_USDT, prepare, setup

CLIENT = Path(__file__).resolve().parents[1] / "clients" / "typescript"
FIXTURES = CLIENT / "test" / "fixtures"
NODE = shutil.which("node")


def write(name: str, prepared: dict, intended: dict, tmp_path: Path) -> None:
    body = json.dumps({"prepared": prepared, "intended": intended}, indent=2) + "\n"
    if os.environ.get("WRITE_CLIENT_FIXTURES") == "1":
        FIXTURES.mkdir(parents=True, exist_ok=True)
        (FIXTURES / name).write_text(body)
    if not NODE or not (CLIENT / "node_modules").is_dir():
        pytest.skip("node or clients/typescript/node_modules not available")
    f = tmp_path / name
    f.write_text(body)
    r = subprocess.run(
        [NODE, "--experimental-strip-types", "--no-warnings", "test/check-fixture.ts", str(f)],
        cwd=CLIENT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr[-2000:]


async def test_prepare_fixture_evm(client, db, chain, tmp_path):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 50_000_000
    dest = Account.create().address
    r = await prepare(client, headers, wid, dest, "12.345678")
    assert r.status_code == 201, r.text
    write(
        "prepared-ethereum-sepolia.json",
        r.json(),
        {"network": SEP, "from": me, "to": dest, "amount": "12.345678", "tokenContract": SEP_USDT},
        tmp_path,
    )


async def test_prepare_fixture_tron(client, db, chain, tmp_path):
    headers, wid, me = await setup(client, db, "tron-nile", NILE_USDT)
    chain.balances[("tron-nile", NILE_USDT, me)] = 5_000_000
    dest = "TCChU6ScbXWfjnTLWj2NnQpWtSwKb1BcP7"
    r = await prepare(client, headers, wid, dest, "1.5", NILE_USDT, "tron-nile")
    assert r.status_code == 201, r.text
    write(
        "prepared-tron-nile.json",
        r.json(),
        {
            "network": "tron-nile",
            "from": me,
            "to": dest,
            "amount": "1.5",
            "tokenContract": NILE_USDT,
        },
        tmp_path,
    )
