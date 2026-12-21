"""Spec §11 acceptance criteria, each run on every supported network (Sepolia, Nile).

Test names carry the criterion number (ac01 … ac12) so the report can map results back to the
spec's table. Every chain fact the backend reports is checked against an independent reader
(tests/acceptance/chains.py), not against the backend itself.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from decimal import Decimal

import pytest
from eth_account import Account
from sqlalchemy import func, select, text

from app.chains import registry
from app.chains.addresses import normalize_evm_address, tron_address_from_bytes20
from app.core.config import get_settings
from app.models import IndexerCursor, Transaction, TransactionEvent
from app.services import indexer_service
from tests.acceptance.conftest import (
    NETS,
    anode,
    cached,
    enable,
    funded_phrase,
    native_balance,
    new_key,
    prove_wallet,
    watch,
)
from tests.conftest import make_admin, signup
from tests.test_live_testnets import _start_cursor

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_ACCEPTANCE") != "1", reason="set RUN_ACCEPTANCE=1"
)

T = "/api/v1/transactions"


def norm(net: str, address: str) -> str:
    return normalize_evm_address(address) if NETS[net]["family"] == "evm" else address


def h(net: str, tx_hash: str) -> str:
    """The backend's canonical hash form: 0x-prefixed lowercase on EVM, bare lowercase on TRON."""
    return tx_hash.lower()


async def settled_transfer(probe, net):
    """A real, already-final transfer of the approved token, with a non-round amount if possible."""

    async def find():
        transfers = await probe.token_transfers()
        if net == "ethereum-sepolia":
            transfers = transfers[: len(transfers) // 2]  # older half: past finality
        odd = [t for t in transfers if t.amount_raw % 10**6 and t.sender != t.recipient]
        return (odd or transfers)[0]

    return await cached(("settled", net), find)


async def scan_until(net: str, target_block: int, passes: int = 15):
    r = None
    for _ in range(passes):
        r = await indexer_service.run_pass(net)
        assert r.action in ("scanned", "idle", "reorg"), r
        if r.to_block is not None and r.to_block >= target_block:
            break
    return r


# -- AC01 Wallet creation ------------------------------------------------------------------------


async def test_ac01_wallet_creation(client, db, net, evidence):
    """Keys generated locally; recovery flow tested; no secret reaches the backend."""
    await enable(db, net)
    w = await anode({"cmd": "wallet"})
    family = NETS[net]["family"]
    phrase = w["phrase"]
    # Recovery: a fresh restore from the words gives the same addresses.
    assert w["restored_evm"] == w["evm"] and w["restored_tron"] == w["tron"]

    # Independently derive the private keys from the phrase (BIP-44) and check the client agrees.
    Account.enable_unaudited_hdwallet_features()
    evm_acct = Account.from_mnemonic(phrase, account_path="m/44'/60'/0'/0/0")
    tron_acct = Account.from_mnemonic(phrase, account_path="m/44'/195'/0'/0/0")
    assert evm_acct.address == w["evm"]
    assert tron_address_from_bytes20(bytes.fromhex(tron_acct.address[2:])) == w["tron"]
    secrets = [phrase, " ".join(phrase.split()[:3]), evm_acct.key.hex(), tron_acct.key.hex()]
    secrets += [s.removeprefix("0x") for s in secrets if s.startswith("0x")]

    sent: list[bytes] = []

    async def record(request):
        sent.append(
            request.url.query + b"\n" + str(request.headers).encode() + b"\n" + request.content
        )

    client.event_hooks["request"].append(record)
    headers, wid, address = await prove_wallet(client, net, phrase)
    await client.get(f"/api/v1/wallets/{wid}/balances", headers=headers)
    await client.get(T, headers=headers)
    assert address == w[family]

    blob = b"\n".join(sent).decode(errors="replace").lower()
    assert len(sent) >= 6
    leaked = [s for s in secrets if s.lower() in blob]
    assert not leaked, "secret material sent to the backend"

    tables = (
        (await db.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))
        .scalars()
        .all()
    )
    dump = ""
    for t in tables:
        dump += (
            await db.execute(
                text(f"SELECT coalesce(string_agg(x::text, E'\\n'), '') FROM \"{t}\" x")
            )
        ).scalar() or ""
    dump = dump.lower()
    assert address.lower() in dump  # the public address is stored, as it should be
    assert not [s for s in secrets if s.lower() in dump], "secret material stored by the backend"
    evidence(
        network=net,
        address=address,
        requests_inspected=len(sent),
        tables_scanned=len(tables),
        secrets_checked=[
            "recovery phrase",
            "phrase fragment",
            "EVM private key",
            "TRON private key",
        ],
        derivation=["m/44'/60'/0'/0/0", "m/44'/195'/0'/0/0"],
    )


# -- AC02 Wallet connection ----------------------------------------------------------------------


async def test_ac02_wallet_connection(client, db, net, evidence):
    """A wallet connects and the one-time, expiring, domain-bound ownership challenge verifies."""
    family = NETS[net]["family"]
    phrase = (await anode({"cmd": "wallet"}))["phrase"]
    other = (await anode({"cmd": "wallet"}))["phrase"]
    t = await signup(client)
    address = (await anode({"cmd": "address", "phrase": phrase, "family": family}))["address"]

    ch = (
        await client.post(
            "/api/v1/wallets/connect",
            headers=t["headers"],
            json={"network": net, "address": address},
        )
    ).json()
    s = get_settings()
    assert ch["message"].startswith(f"{s.app_domain} wants you to prove")
    for part in (
        f"Address: {address}",
        f"URI: {s.app_uri}",
        "Nonce: ",
        "Expiration Time: ",
        f"({net})",
    ):
        assert part in ch["message"], part

    # A signature from a different key is refused.
    wrong = (
        await anode({"cmd": "sign", "phrase": other, "family": family, "message": ch["message"]})
    )["signature"]
    r = await client.post(
        "/api/v1/wallets/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": wrong},
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "signature_invalid"

    # The right signature verifies; replaying it is refused.
    good = (
        await anode({"cmd": "sign", "phrase": phrase, "family": family, "message": ch["message"]})
    )["signature"]
    r = await client.post(
        "/api/v1/wallets/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": good},
    )
    assert r.status_code == 200, r.text
    addr = next(a for a in r.json()["addresses"] if a["network"] == net)
    assert addr["verification_status"] == "verified"
    r2 = await client.post(
        "/api/v1/wallets/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": good},
    )
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "challenge_used"

    # An expired challenge is refused even with a valid signature.
    ch2 = (
        await client.post(
            "/api/v1/wallets/connect",
            headers=t["headers"],
            json={"network": net, "address": address, "wallet_id": r.json()["id"]},
        )
    ).json()
    await db.execute(
        text("UPDATE wallet_challenges SET expires_at = now() - interval '1 second' WHERE id = :i"),
        {"i": ch2["challenge_id"]},
    )
    await db.commit()
    sig2 = (
        await anode({"cmd": "sign", "phrase": phrase, "family": family, "message": ch2["message"]})
    )["signature"]
    r3 = await client.post(
        "/api/v1/wallets/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch2["challenge_id"], "signature": sig2},
    )
    assert r3.status_code in (409, 410), r3.text
    evidence(
        network=net,
        address=address,
        signing_method=ch["signing_method"],
        refused=["signature from another key", "replayed signature", "expired challenge"],
    )


# -- AC03 Balance retrieval ----------------------------------------------------------------------


async def test_ac03_balance_matches_chain(client, db, net, probe, evidence):
    """API result matches the on-chain balance at the reported block."""
    await enable(db, net)
    holder = norm(net, (await settled_transfer(probe, net)).recipient)
    t = await signup(client)
    for _attempt in range(4):
        r = await client.get(
            f"/api/v1/balances/{net}/{holder}",
            headers=t["headers"],
            params={"token": NETS[net]["token"], "refresh": True},
        )
        assert r.status_code == 200, r.text
        b = r.json()[0]
        if NETS[net]["family"] == "evm":
            chain = await probe.balance(holder, b["block_number"])  # exactly the reported block
            break
        # TRON nodes do not serve historical state: read now and retry if a block slipped in.
        chain = await probe.balance(holder)
        if chain == int(b["balance_raw"]):
            break
        await asyncio.sleep(3)
    assert int(b["balance_raw"]) == chain, (b, chain)
    assert Decimal(b["balance"]) == Decimal(chain) / Decimal(10) ** b["decimals"]
    assert b["token_classification"] == "test_token"
    evidence(
        network=net,
        holder=holder,
        block=b["block_number"],
        api_raw=b["balance_raw"],
        chain_raw=str(chain),
        independent_reader=getattr(probe, "rpcs", None) or probe.base,
    )


# -- AC04 Token authenticity ---------------------------------------------------------------------


async def test_ac04_token_authenticity(client, db, net, probe, evidence):
    """Unapproved or wrong-network contracts are rejected or clearly classified."""
    await enable(db, net)
    t = await signup(client)
    holder = norm(net, (await settled_transfer(probe, net)).recipient)
    other = await cached(("other", net), probe.other_token_transfer)
    evm = NETS[net]["family"] == "evm"
    wrong_network = NETS["tron-nile"]["token"] if evm else NETS["ethereum-sepolia"]["token"]
    mainnet = (
        "0xdAC17F958D2ee523a2206206994597C13D831ec7"
        if evm
        else "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    )

    refused = {}
    for label, contract in (
        ("unapproved contract", other.contract),
        ("mainnet USDT on a testnet", mainnet),
        ("other network's contract", wrong_network),
    ):
        r = await client.get(
            f"/api/v1/balances/{net}/{holder}", headers=t["headers"], params={"token": contract}
        )
        assert r.status_code in (404, 422), (label, r.status_code, r.text)
        refused[label] = r.json()["error"]["code"]

    # Only the approved token is listed, and it is labelled for what it is.
    toks = [
        x
        for x in (await client.get("/api/v1/tokens", headers=t["headers"])).json()
        if x["network"] == net
    ]
    assert [x["contract_address"].lower() for x in toks] == [NETS[net]["token"].lower()]
    assert toks[0]["classification"] == "test_token" and "no value" in toks[0]["issuer"].lower()

    # A real transfer of an unapproved token is never reported as a USDT transfer.
    lookup = (
        await client.get(f"{T}/hash/{other.tx_hash}", headers=t["headers"], params={"network": net})
    ).json()
    assert (
        lookup["mined"]
        and lookup["approved_transfers"] == []
        and lookup["other_transfer_events"] >= 1
    )
    headers, wid = await watch(db, client, net, norm(net, other.recipient))
    tx = (
        await client.post(
            f"{T}/submit",
            headers=headers,
            json={"network": net, "wallet_id": wid, "transaction_hash": other.tx_hash},
        )
    ).json()
    assert tx["status"] == "FAILED" and tx["amount_raw"] is None, tx

    # An unverified token cannot be enabled by an admin.
    a = await signup(client)
    await make_admin(db, a["email"])
    mainnet_id = next(
        x["id"]
        for x in (await client.get("/api/v1/admin/tokens", headers=a["headers"])).json()
        if x["contract_address"] == mainnet
    )
    r = await client.post(f"/api/v1/admin/tokens/{mainnet_id}/enable", headers=a["headers"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "token_not_verified"
    evidence(
        network=net,
        refused_balance_queries=refused,
        unapproved_contract=other.contract,
        unapproved_tx=other.tx_hash,
        unapproved_tx_status=tx["status"],
        failure_reason=tx["failure_reason"],
        enable_unverified="token_not_verified",
    )


# -- AC05 Incoming transfer ----------------------------------------------------------------------


async def test_ac05_incoming_transfer_detected(client, db, net, probe, evidence):
    """The listener detects the correct Transfer event and verifies it independently."""
    await enable(db, net)
    tr = await settled_transfer(probe, net)
    headers, wid = await watch(db, client, net, norm(net, tr.recipient))
    from app.models import BlockchainNetwork

    n = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.key == net))
    await _start_cursor(db, n, tr.block - 3)
    await scan_until(net, tr.block)
    items = (
        await client.get(T, headers=headers, params={"direction": "incoming", "limit": 100})
    ).json()["items"]
    mine = [i for i in items if i["tx_hash"] == h(net, tr.tx_hash)]
    assert mine, items
    got = mine[0]
    assert got["status"] == "FINALIZED" and got["is_final"]
    assert int(got["amount_raw"]) == tr.amount_raw
    assert got["from_address"].lower() == norm(net, tr.sender).lower()
    assert got["token"]["contract"].lower() == NETS[net]["token"].lower()
    row = await db.scalar(select(Transaction).where(Transaction.tx_hash == h(net, tr.tx_hash)))
    assert (
        row.discovered_by == "listener" and row.submitted_by_user_id is None
    )  # nobody submitted it
    evidence(
        network=net,
        tx_hash=tr.tx_hash,
        block=tr.block,
        amount_raw=str(tr.amount_raw),
        status=got["status"],
        recipient=tr.recipient,
        source="listener scan, cross-checked with independent event read",
    )


# -- AC06 Outgoing transfer (needs test funds) ---------------------------------------------------


async def test_ac06_outgoing_transfer_end_to_end(client, db, net, probe, evidence):
    """Wallet approval required; the backend verifies the actual on-chain result.

    Uses the funded demo wallet (clients/typescript/demo.seed) to send 1 test USDT to a fresh
    wallet owned by a second user, so the same run also proves incoming detection for a
    recipient that proved ownership for real.
    """
    # 1. The backend cannot sign: no endpoint accepts key material.
    spec = json.dumps(registry_free_openapi()).lower()
    for word in ("private_key", "privatekey", "mnemonic", "seed_phrase", "secret_key"):
        assert word not in spec, word

    phrase = funded_phrase()
    family = NETS[net]["family"]
    if not phrase:
        pytest.skip("BLOCKED: no funded test wallet (clients/typescript/demo.seed)")
    sender = (await anode({"cmd": "address", "phrase": phrase, "family": family}))["address"]
    token_bal = await probe.balance(sender)
    native = await native_balance(net, sender)
    min_native = 10**15 if family == "evm" else 15_000_000  # 0.001 ETH / 15 TRX
    if token_bal < 10**6 or native < min_native:
        pytest.skip(f"BLOCKED: fund {sender} on {net} (test USDT {token_bal}, native {native})")

    await enable(db, net)
    a_headers, a_wid, _ = await prove_wallet(client, net, phrase)
    recipient_phrase = (await anode({"cmd": "wallet"}))["phrase"]
    b_headers, b_wid, b_addr = await prove_wallet(client, net, recipient_phrase)

    from app.models import BlockchainNetwork

    n = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.key == net))
    start = await probe.head()
    await _start_cursor(db, n, start - 1)

    body = {
        "network": net,
        "wallet_id": a_wid,
        "token_contract": NETS[net]["token"],
        "to_address": b_addr,
        "amount": "1",
    }
    p = await client.post(
        f"{T}/prepare", headers={**a_headers, "Idempotency-Key": new_key()}, json=body
    )
    assert p.status_code == 201, p.text
    prepared = p.json()
    assert "never signs" in prepared["note"]

    # 2. Signed and broadcast by the mobile client, after its own pre-sign check.
    intended = {
        "network": net,
        "from": sender,
        "to": b_addr,
        "amount": "1",
        "tokenContract": NETS[net]["token"],
    }
    tx_hash = (
        await anode(
            {
                "cmd": "send",
                "phrase": phrase,
                "network": net,
                "rpc": NETS[net]["rpc"],
                "prepared": prepared,
                "intended": intended,
            }
        )
    )["hash"]
    s = await client.post(
        f"{T}/submit",
        headers=a_headers,
        json={
            "network": net,
            "wallet_id": a_wid,
            "transaction_hash": tx_hash,
            "intent_id": prepared["intent_id"],
        },
    )
    assert s.status_code == 200, s.text
    tx_id = s.json()["id"]

    # 3. The backend follows it to finality on its own.
    seen = []
    deadline = asyncio.get_running_loop().time() + 25 * 60
    while True:
        r = await client.post(
            f"{T}/verify", headers=a_headers, json={"network": net, "transaction_hash": tx_hash}
        )
        st = r.json().get("status") if r.status_code == 200 else None
        if st and (not seen or seen[-1] != st):
            seen.append(st)
        if (
            st in ("FINALIZED", "FAILED", "DROPPED", "REPLACED")
            or asyncio.get_running_loop().time() > deadline
        ):
            break
        await asyncio.sleep(20)
    out = (await client.get(f"{T}/{tx_id}", headers=a_headers)).json()
    assert out["status"] == "FINALIZED", seen
    assert out["amount_raw"] == "1000000" and out["to_address"].lower() == b_addr.lower()

    # Chain says the same, independently.
    assert await probe.balance(b_addr) == 1_000_000

    # 4. The recipient (a real, signature-proven wallet) sees it as incoming via the listener.
    await scan_until(net, out["block_number"], passes=40)
    inc = (await client.get(T, headers=b_headers, params={"direction": "incoming"})).json()["items"]
    assert [i["status"] for i in inc if i["tx_hash"] == out["tx_hash"]] == ["FINALIZED"]
    evidence(
        network=net,
        tx_hash=out["tx_hash"],
        explorer=out["explorer_url"],
        statuses=seen,
        block=out["block_number"],
        sender=sender,
        recipient=b_addr,
        amount_raw=out["amount_raw"],
    )


def registry_free_openapi() -> dict:
    from app.main import create_app

    return create_app().openapi()


# -- AC07 Failed transaction ---------------------------------------------------------------------


async def test_ac07_failed_transaction_never_success(client, db, net, probe, evidence):
    """A failed / reverted transaction is never shown as successful."""
    await enable(db, net)
    failed = await cached(("failed", net), probe.failed_tx)
    headers, wid = await watch(db, client, net, norm(net, failed.sender))
    lookup = (
        await client.get(f"{T}/hash/{failed.tx_hash}", headers=headers, params={"network": net})
    ).json()
    assert lookup["mined"] and lookup["success"] is False and lookup["approved_transfers"] == []

    r = await client.post(
        f"{T}/submit",
        headers=headers,
        json={"network": net, "wallet_id": wid, "transaction_hash": failed.tx_hash},
    )
    assert r.status_code == 200, r.text
    tx = r.json()
    assert tx["status"] == "FAILED" and tx["is_final"] and tx["amount_raw"] is None
    for _ in range(2):  # re-verification cannot flip it
        again = (
            await client.post(
                f"{T}/verify",
                headers=headers,
                json={"network": net, "transaction_hash": failed.tx_hash},
            )
        ).json()
        assert again["status"] == "FAILED"
    hist = (await client.get(T, headers=headers, params={"status": "CONFIRMED,FINALIZED"})).json()
    assert hist["total"] == 0
    notes = (await client.get("/api/v1/notifications", headers=headers)).json()["items"]
    assert all(n["type"] not in ("transaction.confirmed", "transaction.finalized") for n in notes)
    evidence(
        network=net,
        tx_hash=failed.tx_hash,
        block=failed.block,
        chain_result=failed.reason,
        status=tx["status"],
        failure_reason=tx["failure_reason"],
    )


# -- AC08 Duplicate processing -------------------------------------------------------------------


async def test_ac08_no_duplicate_records(client, db, net, probe, evidence):
    """Repeated events or API requests do not create duplicate records."""
    await enable(db, net)
    tr = await settled_transfer(probe, net)
    headers, wid = await watch(db, client, net, norm(net, tr.recipient))

    async def counts():
        txs = await db.scalar(
            select(func.count())
            .select_from(Transaction)
            .where(Transaction.tx_hash == h(net, tr.tx_hash))
        )
        evs = await db.scalar(
            select(func.count())
            .select_from(TransactionEvent)
            .join(Transaction)
            .where(Transaction.tx_hash == h(net, tr.tx_hash), TransactionEvent.removed_at.is_(None))
        )
        return txs, evs

    first = (
        await client.post(
            f"{T}/submit",
            headers=headers,
            json={"network": net, "wallet_id": wid, "transaction_hash": tr.tx_hash},
        )
    ).json()
    base = await counts()
    for _ in range(3):  # same hash again, upper-case, and via verify
        await client.post(
            f"{T}/submit",
            headers=headers,
            json={
                "network": net,
                "wallet_id": wid,
                "transaction_hash": tr.tx_hash.upper().replace("0X", "0x"),
            },
        )
        await client.post(
            f"{T}/verify", headers=headers, json={"network": net, "transaction_hash": tr.tx_hash}
        )
    # The listener re-processing the same blocks twice (a replay) adds nothing either.
    for _ in range(2):
        await indexer_service.replay(net, tr.block, tr.block)
    after = await counts()
    assert base == after and base[0] == 1 and base[1] >= 1, (base, after)

    # Idempotent prepare (needs a balance: use the funded wallet when present).
    idem = "skipped (no funded wallet)"
    phrase = funded_phrase()
    if phrase:
        family = NETS[net]["family"]
        sender = (await anode({"cmd": "address", "phrase": phrase, "family": family}))["address"]
        if await probe.balance(sender) >= 10**6:
            a_headers, a_wid, _ = await prove_wallet(client, net, phrase)
            key = new_key()
            body = {
                "network": net,
                "wallet_id": a_wid,
                "token_contract": NETS[net]["token"],
                "to_address": norm(net, tr.sender),
                "amount": "1",
            }
            p1 = (
                await client.post(
                    f"{T}/prepare", headers={**a_headers, "Idempotency-Key": key}, json=body
                )
            ).json()
            p2 = (
                await client.post(
                    f"{T}/prepare", headers={**a_headers, "Idempotency-Key": key}, json=body
                )
            ).json()
            assert p1["intent_id"] == p2["intent_id"]
            idem = "same intent returned for a repeated Idempotency-Key"
    evidence(
        network=net,
        tx_hash=tr.tx_hash,
        records=base[0],
        events=base[1],
        repeats=["submit x4 (incl. case variant)", "verify x3", "listener replay x2"],
        prepare=idem,
        first_status=first["status"],
    )


# -- AC09 RPC outage -----------------------------------------------------------------------------


@pytest.fixture
def rpc_override(monkeypatch):
    def set_urls(net: str, urls: list[str]):
        monkeypatch.setattr(get_settings(), "rpc_urls", {**get_settings().rpc_urls, net: urls})
        registry._adapters.clear()

    yield set_urls
    registry._adapters.clear()


DEAD = "http://127.0.0.1:9"  # refuses connections immediately


async def test_ac09_rpc_outage(client, db, net, probe, rpc_override, evidence):
    """Retries safely; no false success; the indexer resumes from its persisted cursor."""
    from app.core.config import rpc_urls_for
    from app.models import BlockchainNetwork

    await enable(db, net)
    real = rpc_urls_for(net)
    tr = await settled_transfer(probe, net)
    holder = norm(net, tr.recipient)
    t = await signup(client)

    # 1. Primary provider down: the backup answers, the result is still the chain's.
    rpc_override(net, [DEAD, *real])
    r = await client.get(
        f"/api/v1/balances/{net}/{holder}",
        headers=t["headers"],
        params={"token": NETS[net]["token"], "refresh": True},
    )
    assert r.status_code == 200, r.text
    failover_raw = r.json()[0]["balance_raw"]

    # 2. Every provider down: an explicit error, never a zero balance or a success.
    rpc_override(net, [DEAD, DEAD])
    r = await client.get(
        f"/api/v1/balances/{net}/{holder}",
        headers=t["headers"],
        params={"token": NETS[net]["token"], "refresh": True},
    )
    assert r.status_code == 503 and r.json()["error"]["code"] == "chain_unavailable", r.text
    headers, wid = await watch(db, client, net, holder)
    r = await client.post(
        f"{T}/submit",
        headers=headers,
        json={"network": net, "wallet_id": wid, "transaction_hash": tr.tx_hash},
    )
    assert r.status_code in (200, 503), r.text
    row = await db.scalar(select(Transaction).where(Transaction.tx_hash == h(net, tr.tx_hash)))
    assert (
        row is not None and row.status.value == "PENDING" and row.amount_raw is None
    )  # no false success

    # The listener does not move its cursor while blind.
    n = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.key == net))
    nid = n.id  # plain value: survives expire_all()
    rpc_override(net, real)
    await _start_cursor(db, n, tr.block - 3)
    rpc_override(net, [DEAD, DEAD])
    before = await db.scalar(
        select(IndexerCursor.last_block_number).where(IndexerCursor.network_id == nid)
    )
    res = await indexer_service.run_pass(net)
    assert res.action == "error", res
    db.expire_all()
    still = await db.scalar(
        select(IndexerCursor.last_block_number).where(IndexerCursor.network_id == nid)
    )
    assert still == before

    # 3. Providers back: the listener resumes exactly after the persisted cursor and the pending
    #    transaction reaches the chain's real answer.
    rpc_override(net, real)
    res = await indexer_service.run_pass(net)
    assert res.action == "scanned" and res.from_block == before + 1, res
    await scan_until(net, tr.block)
    r = await client.post(
        f"{T}/verify", headers=headers, json={"network": net, "transaction_hash": tr.tx_hash}
    )
    assert r.status_code == 200 and r.json()["status"] == "FINALIZED", r.text
    assert int(r.json()["amount_raw"]) == tr.amount_raw
    evidence(
        network=net,
        failover_balance_raw=failover_raw,
        all_down="503 chain_unavailable",
        pending_kept=True,
        cursor_held_at=before,
        resumed_from=before + 1,
        final_status="FINALIZED",
    )


# -- AC10 Reorganisation -------------------------------------------------------------------------


async def test_ac10_reorg_drill(client, db, net, probe, evidence):
    """Affected events and statuses are reconciled and corrected.

    Public testnets cannot be made to reorganise on demand, so this drill makes the backend's own
    view wrong instead: it rewrites the stored hashes of the last blocks it indexed, as if they had
    been on a fork, and checks that the listener detects the divergence against the live chain,
    rolls back to the common ancestor, re-scans the canonical blocks and ends with the chain's
    hashes. Status corrections themselves (CONFIRMED -> PENDING -> re-mined, FINALIZED never
    rewritten) are covered deterministically in tests/test_indexer.py and test_transactions.py.
    """
    from app.models import BlockchainNetwork, IndexerBlock

    await enable(db, net)
    tr = await settled_transfer(probe, net)
    headers, wid = await watch(db, client, net, norm(net, tr.recipient))
    n = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.key == net))
    nid = n.id  # plain value: survives expire_all()
    await _start_cursor(db, n, tr.block - 4)
    await scan_until(net, tr.block + 2)
    cur = await db.scalar(select(IndexerCursor).where(IndexerCursor.network_id == nid))
    tip = cur.last_block_number
    depth = 3

    forged = "0x" + "ee" * 32 if NETS[net]["family"] == "evm" else "ee" * 32
    await db.execute(
        text(
            "UPDATE indexer_blocks SET block_hash = :f || block_number::text "
            "WHERE network_id = :n AND block_number > :b"
        ),
        {"f": forged[:-8], "n": nid, "b": tip - depth},
    )
    await db.execute(
        text("UPDATE indexer_cursors SET last_block_hash = :f WHERE network_id = :n"),
        {"f": forged, "n": nid},
    )
    await db.commit()

    res = await indexer_service.run_pass(net)
    assert res.action == "reorg" and res.reorg_depth is not None and res.reorg_depth >= depth, res
    audit = (
        await db.execute(
            text(
                "SELECT details FROM audit_logs WHERE action = 'indexer.reorg' ORDER BY created_at DESC LIMIT 1"
            )
        )
    ).scalar()
    assert audit and audit["network"] == net

    await scan_until(net, tip + 1)
    db.expire_all()
    stored = dict(
        (
            await db.execute(
                select(IndexerBlock.block_number, IndexerBlock.block_hash).where(
                    IndexerBlock.network_id == nid,
                    IndexerBlock.block_number > tip - depth,
                    IndexerBlock.block_number <= tip,
                )
            )
        ).all()
    )
    from app.chains.registry import get_adapter

    n = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.id == nid))
    adapter = get_adapter(n)
    for num, hsh in stored.items():
        assert hsh.lower() == (await adapter.block_hash_at(num)).lower(), num
    # The final transfer that was below the forged range is untouched.
    items = (await client.get(T, headers=headers)).json()["items"]
    assert [i["status"] for i in items if i["tx_hash"] == h(net, tr.tx_hash)] == ["FINALIZED"]
    evidence(
        network=net,
        forged_blocks=f"{tip - depth + 1}..{tip}",
        detected_depth=res.reorg_depth,
        rescanned_and_matching_chain=len(stored),
        final_transfer_unchanged=tr.tx_hash,
    )


# -- AC11 Access control -------------------------------------------------------------------------


async def test_ac11_access_control(client, db, net, probe, evidence):
    """Users cannot read or modify another user's private application records."""
    await enable(db, net)
    tr = await settled_transfer(probe, net)
    phrase = (await anode({"cmd": "wallet"}))["phrase"]
    a_headers, a_wid, _ = await prove_wallet(client, net, phrase)
    w_headers, w_wid = await watch(db, client, net, norm(net, tr.recipient))
    tx = (
        await client.post(
            f"{T}/submit",
            headers=w_headers,
            json={"network": net, "wallet_id": w_wid, "transaction_hash": tr.tx_hash},
        )
    ).json()
    note = (await client.get("/api/v1/notifications", headers=w_headers)).json()["items"]

    b = (await signup(client))["headers"]
    checks = {
        "read transaction": await client.get(f"{T}/{tx['id']}", headers=b),
        "read wallet": await client.get(f"/api/v1/wallets/{w_wid}", headers=b),
        "wallet balances": await client.get(f"/api/v1/wallets/{a_wid}/balances", headers=b),
        "disconnect wallet": await client.delete(f"/api/v1/wallets/{a_wid}", headers=b),
        "submit with their wallet": await client.post(
            f"{T}/submit",
            headers=b,
            json={"network": net, "wallet_id": w_wid, "transaction_hash": tr.tx_hash},
        ),
        "history filtered by their wallet": await client.get(
            T, headers=b, params={"wallet_id": w_wid}
        ),
        "admin status": await client.get("/api/v1/admin/status", headers=b),
        "admin audit logs": await client.get("/api/v1/admin/audit-logs", headers=b),
        "no token": await client.get(T),
    }
    if note:
        checks["mark their notification read"] = await client.post(
            f"/api/v1/notifications/{note[0]['id']}/read", headers=b
        )
    codes = {k: v.status_code for k, v in checks.items()}
    for k, c in codes.items():
        assert c in (401, 403, 404), (k, c, checks[k].text)
    assert codes["no token"] == 401 and codes["admin status"] == 403
    mine = (await client.get(T, headers=b)).json()
    assert mine["total"] == 0  # the other user's transfer is not in B's history
    # A wallet still exists and is unchanged after B's attempt to disconnect it.
    assert (await client.get(f"/api/v1/wallets/{a_wid}", headers=a_headers)).json()[
        "status"
    ] == "active"
    # The read-only chain lookup is public data, but exposes no user record.
    lk = (await client.get(f"{T}/hash/{tr.tx_hash}", headers=b, params={"network": net})).json()
    assert "id" not in lk and lk.get("source") == "blockchain"
    evidence(network=net, refused=codes)


# -- AC12 Amount precision -----------------------------------------------------------------------


async def test_ac12_amount_precision(client, db, net, probe, evidence):
    """No floating-point rounding; raw units and decimals are correct."""
    await enable(db, net)
    transfers = await cached(("transfers", net), probe.token_transfers)
    settled = [t for t in transfers[: max(1, len(transfers) // 2)] if t.sender != t.recipient]
    # The most awkward real amounts: ones that floats would round (many significant digits).
    picks = sorted(settled, key=lambda t: (-len(str(t.amount_raw).rstrip("0")), t.block))[:2]
    checked = []
    for tr in picks:
        headers, wid = await watch(db, client, net, norm(net, tr.recipient))
        r = await client.post(
            f"{T}/submit",
            headers=headers,
            json={"network": net, "wallet_id": wid, "transaction_hash": tr.tx_hash},
        )
        body = r.json()
        assert isinstance(body["amount_raw"], str) and isinstance(body["amount"], str)
        assert re.search(r'"amount_raw":\s*"\d+"', r.text)  # a string on the wire, never a number
        # Every approved-token transfer in the transaction, exactly as the chain logged it.
        on_chain = sorted(
            (norm(net, x.sender).lower(), norm(net, x.recipient).lower(), x.amount_raw)
            for x in transfers
            if x.tx_hash == tr.tx_hash
        )
        detail = (await client.get(f"{T}/{body['id']}", headers=headers)).json()
        events = [e for e in detail["events"] if not e["removed"]]
        got = sorted(
            (e["from_address"].lower(), e["to_address"].lower(), int(e["amount_raw"]))
            for e in events
        )
        assert got == on_chain, (got, on_chain)
        for e in events:
            assert Decimal(e["amount"]) == Decimal(int(e["amount_raw"])).scaleb(-6)  # 6 decimals
        # The summary is the total the chain logged between its two parties, not just the first.
        pair = (body["from_address"].lower(), body["to_address"].lower())
        assert int(body["amount_raw"]) == sum(x[2] for x in on_chain if (x[0], x[1]) == pair)
        assert Decimal(body["amount"]) == Decimal(int(body["amount_raw"])).scaleb(-6)
        checked.append(
            {
                "tx_hash": tr.tx_hash,
                "events": [str(x[2]) for x in on_chain],
                "api_events": [e["amount"] for e in events],
            }
        )
    # Balances: raw and formatted agree exactly for a holder with a large balance.
    holder = max(settled, key=lambda t: t.amount_raw).recipient
    t = await signup(client)
    b = (
        await client.get(
            f"/api/v1/balances/{net}/{norm(net, holder)}",
            headers=t["headers"],
            params={"token": NETS[net]["token"]},
        )
    ).json()[0]
    assert Decimal(b["balance"]) == Decimal(int(b["balance_raw"])).scaleb(-b["decimals"])
    evidence(
        network=net,
        transfers=checked,
        balance={"raw": b["balance_raw"], "formatted": b["balance"], "decimals": b["decimals"]},
    )
