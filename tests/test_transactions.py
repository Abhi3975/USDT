"""Phase 3: verification engine, status model and transaction endpoints (spec §5, §11)."""

from eth_account import Account
from sqlalchemy import text

from app.chains.addresses import normalize_tron_address
from app.workers import verification as worker
from tests.conftest import enable_token, signup
from tests.fake_chain import FakeTx, transfer
from tests.test_chains import tron_sign
from tests.test_wallets import connect, evm_sign

T = "/api/v1/transactions"
SEP = "ethereum-sepolia"
SEP_USDT = "0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0"
NILE_USDT = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
H1 = "0x" + "a1" * 32
H2 = "0x" + "b2" * 32


async def verified_wallet(client, headers, network=SEP):
    acct = Account.create()
    if network == SEP:
        address = acct.address
        ch = (await connect(client, headers, network, address)).json()
        sig = evm_sign(acct, ch["message"])
    else:
        address, _ = tron_sign(acct.key, "x")
        ch = (await connect(client, headers, network, address)).json()
        _, sig = tron_sign(acct.key, ch["message"])
    r = await client.post(
        "/api/v1/wallets/verify-ownership",
        headers=headers,
        json={"challenge_id": ch["challenge_id"], "signature": sig},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"], address


async def setup(client, db, network=SEP, token=SEP_USDT):
    t = await signup(client)
    await enable_token(db, token)
    wid, addr = await verified_wallet(client, t["headers"], network)
    return t["headers"], wid, addr


async def submit(client, headers, wid, h=H1, network=SEP, **extra):
    return await client.post(
        f"{T}/submit",
        headers=headers,
        json={"network": network, "wallet_id": wid, "transaction_hash": h, **extra},
    )


async def verify(client, headers, h=H1, network=SEP):
    return await client.post(
        f"{T}/verify", headers=headers, json={"network": network, "transaction_hash": h}
    )


def statuses(body):
    return [x["to_status"] for x in body["history"]]


# -- the happy path: PENDING -> CONFIRMED -> FINALIZED ------------------------------------------


async def test_full_lifecycle_derived_from_chain(client, db, chain):
    headers, wid, me = await setup(client, db)
    dest = Account.create().address
    chain.txs[H1] = FakeTx(sender=me, mined=False)  # broadcast, in mempool

    r = await submit(client, headers, wid)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "PENDING" and r.json()["block_number"] is None

    tx = chain.txs[H1]
    tx.mined, tx.transfers = True, [transfer(SEP_USDT, me, dest, 12_500_000)]
    b = (await verify(client, headers)).json()
    assert b["status"] == "CONFIRMED"
    assert b["from_address"] == me and b["to_address"] == dest  # from the chain, not the client
    assert b["amount_raw"] == "12500000" and b["amount"] == "12.50"
    assert b["token"]["contract"] == SEP_USDT and b["token"]["classification"] == "test_token"
    assert b["block_number"] == 990 and b["block_hash"] == "0x" + "11" * 32
    assert b["confirmations"] == 11 and b["direction"] == "outgoing"
    assert b["explorer_url"].endswith(f"/tx/{H1}")
    [ev] = b["events"]
    assert ev["log_index"] == 0 and ev["removed"] is False

    tx.final = True
    b = (await verify(client, headers)).json()
    assert b["status"] == "FINALIZED" and b["finalized_at"] is not None
    assert statuses(b) == ["PENDING", "CONFIRMED", "FINALIZED"]

    # Terminal: a later chain change can't move it; nothing more is read.
    tx.success = False
    assert (await verify(client, headers)).json()["status"] == "FINALIZED"

    notes = (await db.execute(text("SELECT type FROM notifications ORDER BY created_at"))).scalars()
    assert list(notes) == ["transaction.confirmed", "transaction.finalized"]


async def test_tron_lifecycle(client, db, chain):
    headers, wid, me = await setup(client, db, "tron-nile", NILE_USDT)
    dest = normalize_tron_address("TCChU6ScbXWfjnTLWj2NnQpWtSwKb1BcP7")
    h = "c3" * 32
    chain.txs[h] = FakeTx(
        sender=me, nonce=None, final=True, transfers=[transfer(NILE_USDT, me, dest, 1_000_000)]
    )
    r = await submit(client, headers, wid, h="0x" + h.upper(), network="tron-nile")
    b = r.json()
    assert r.status_code == 200 and b["status"] == "FINALIZED", r.text
    assert b["tx_hash"] == h and b["amount"] == "1.00"  # normalised hash, no 0x
    assert b["explorer_url"].endswith(f"/#/transaction/{h}")


# -- spec §5 failure checks -----------------------------------------------------------------------


async def test_reverted_transaction_is_failed(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(sender=me, success=False, failure_reason="REVERT: balance too low")
    b = (await submit(client, headers, wid)).json()
    assert b["status"] == "FAILED" and "REVERT" in b["failure_reason"]
    assert b["events"] == [] and b["amount_raw"] is None


async def test_unapproved_token_transfer_is_failed(client, db, chain):
    """A look-alike 'USDT' contract never counts, even with a perfect Transfer event."""
    headers, wid, me = await setup(client, db)
    fake_usdt = Account.create().address
    chain.txs[H1] = FakeTx(
        sender=me, transfers=[transfer(fake_usdt, me, Account.create().address, 10**9)]
    )
    b = (await submit(client, headers, wid)).json()
    assert b["status"] == "FAILED" and "no transfer of an approved token" in b["failure_reason"]
    assert b["events"] == []


async def test_transfer_not_involving_my_wallet_is_failed(client, db, chain):
    """Submitting someone else's genuine USDT transfer doesn't make it yours."""
    headers, wid, _ = await setup(client, db)
    a, b_ = Account.create().address, Account.create().address
    chain.txs[H1] = FakeTx(sender=a, transfers=[transfer(SEP_USDT, a, b_, 5_000_000)])
    b = (await submit(client, headers, wid)).json()
    assert b["status"] == "FAILED" and "submitting wallet" in b["failure_reason"]
    # No summary token on a failed tx, but the on-chain event keeps its token's decimals.
    assert b["amount"] is None
    assert [(e["amount_raw"], e["amount"]) for e in b["events"]] == [("5000000", "5.00")]


async def test_incoming_transfer_to_my_wallet(client, db, chain):
    headers, wid, me = await setup(client, db)
    other = Account.create().address
    chain.txs[H1] = FakeTx(sender=other, transfers=[transfer(SEP_USDT, other, me, 7_000_000)])
    b = (await submit(client, headers, wid)).json()
    assert b["status"] == "CONFIRMED" and b["direction"] == "incoming"


async def test_unknown_hash_stays_pending_then_drops(client, db, chain):
    headers, wid, _ = await setup(client, db)
    b = (await submit(client, headers, wid)).json()
    assert b["status"] == "PENDING"
    await db.execute(text("UPDATE transactions SET submitted_at = now() - interval '2 hours'"))
    await db.commit()
    b = (await verify(client, headers)).json()
    assert b["status"] == "DROPPED" and statuses(b) == ["PENDING", "DROPPED"]


async def test_replaced_by_same_nonce(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(sender=me, mined=False, nonce=7)
    await submit(client, headers, wid)
    del chain.txs[H1]  # gone from the mempool...
    chain.used_nonces[me] = 8  # ...and nonce 7 was mined by a different transaction
    b = (await verify(client, headers)).json()
    assert b["status"] == "REPLACED" and "nonce 7" in b["history"][-1]["reason"]


async def test_invalid_hash_format(client, db, chain):
    headers, wid, _ = await setup(client, db)
    r = await submit(client, headers, wid, h="a1" * 32)  # EVM needs 0x
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_tx_hash"


# -- duplicates and idempotency -------------------------------------------------------------------


async def test_duplicate_submission_is_idempotent(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(
        sender=me, transfers=[transfer(SEP_USDT, me, Account.create().address, 1)]
    )
    first = (await submit(client, headers, wid)).json()
    second = (await submit(client, headers, wid)).json()
    assert first["id"] == second["id"]
    n = await db.scalar(text("SELECT count(*) FROM transactions"))
    e = await db.scalar(text("SELECT count(*) FROM transaction_events"))
    assert n == 1 and e == 1  # verifying twice doesn't duplicate events either


async def test_other_user_cannot_see_or_verify_my_transaction(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(
        sender=me, transfers=[transfer(SEP_USDT, me, Account.create().address, 1)]
    )
    tx_id = (await submit(client, headers, wid)).json()["id"]
    other = await signup(client)
    assert (await client.get(f"{T}/{tx_id}", headers=other["headers"])).status_code == 404
    assert (await verify(client, other["headers"])).status_code == 404
    assert (await client.get(T, headers=other["headers"])).json()["total"] == 0
    # The hash endpoint falls back to a read-only chain lookup, not my record.
    r = await client.get(f"{T}/hash/{H1}", headers=other["headers"], params={"network": SEP})
    assert r.status_code == 200 and "id" not in r.json() and r.json()["source"] == "blockchain"


async def test_recipient_sees_transfer_into_their_wallet(client, db, chain):
    headers, wid, me = await setup(client, db)
    bob = await signup(client)
    _, bob_addr = await verified_wallet(client, bob["headers"])
    chain.txs[H1] = FakeTx(sender=me, transfers=[transfer(SEP_USDT, me, bob_addr, 3_000_000)])
    await submit(client, headers, wid)
    listed = (await client.get(T, headers=bob["headers"])).json()
    assert listed["total"] == 1 and listed["items"][0]["direction"] == "incoming"


# -- reorgs ---------------------------------------------------------------------------------------


async def test_reorg_removes_then_remines(client, db, chain):
    headers, wid, me = await setup(client, db)
    dest = Account.create().address
    chain.txs[H1] = FakeTx(sender=me, transfers=[transfer(SEP_USDT, me, dest, 9)])
    assert (await submit(client, headers, wid)).json()["status"] == "CONFIRMED"

    chain.txs[H1].mined = False  # block orphaned; tx back in the mempool
    b = (await verify(client, headers)).json()
    assert b["status"] == "PENDING" and b["block_number"] is None
    assert b["events"][0]["removed"] is True
    assert "reorg" in b["history"][-1]["reason"]

    tx = chain.txs[H1]
    tx.mined, tx.block_number, tx.block_hash = True, 995, "0x" + "22" * 32
    b = (await verify(client, headers)).json()
    assert b["status"] == "CONFIRMED" and b["block_number"] == 995
    assert b["block_hash"] == "0x" + "22" * 32
    [ev] = b["events"]  # same event row, restored with the new block
    assert ev["removed"] is False and ev["block_number"] == 995
    assert statuses(b) == ["PENDING", "CONFIRMED", "PENDING", "CONFIRMED"]


async def test_block_moved_without_pending_gap(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(
        sender=me, transfers=[transfer(SEP_USDT, me, Account.create().address, 9)]
    )
    await submit(client, headers, wid)
    chain.txs[H1].block_hash, chain.txs[H1].block_number = "0x" + "33" * 32, 991
    b = (await verify(client, headers)).json()
    assert b["status"] == "CONFIRMED" and b["block_hash"] == "0x" + "33" * 32
    assert b["events"][0]["removed"] is False and b["events"][0]["block_number"] == 991


async def test_non_canonical_block_never_confirms(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(
        sender=me,
        canonical=False,
        final=True,
        transfers=[transfer(SEP_USDT, me, Account.create().address, 9)],
    )
    b = (await submit(client, headers, wid)).json()
    assert b["status"] == "PENDING"


# -- chain outages: status is never upgraded on missing data -------------------------------------


async def test_chain_down_on_submit_defers(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.down.add(SEP)
    r = await submit(client, headers, wid)
    assert r.status_code == 200 and r.json()["status"] == "PENDING"
    assert r.json()["verification_deferred"] is True
    r = await verify(client, headers)
    assert r.status_code == 503 and r.json()["error"]["code"] == "chain_unavailable"

    chain.down.clear()
    chain.txs[H1] = FakeTx(
        sender=me, transfers=[transfer(SEP_USDT, me, Account.create().address, 4)]
    )
    await db.execute(text("UPDATE transactions SET last_checked_at = now() - interval '1 hour'"))
    await db.commit()
    stats = await worker.run_once()
    assert stats["checked"] == 1
    got = (await client.get(T, headers=headers)).json()["items"][0]
    assert got["status"] == "CONFIRMED"


# -- prepare --------------------------------------------------------------------------------------


async def prepare(client, headers, wid, to, amount="10.5", token=SEP_USDT, network=SEP):
    return await client.post(
        f"{T}/prepare",
        headers=headers,
        json={
            "network": network,
            "wallet_id": wid,
            "token_contract": token,
            "to_address": to,
            "amount": amount,
        },
    )


async def test_prepare_returns_unsigned_call_and_records_intent(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 50_000_000
    dest = Account.create().address
    r = await prepare(client, headers, wid, dest.lower())
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["amount_raw"] == "10500000" and p["to_address"] == dest and p["from_address"] == me
    assert p["token_balance"] == "50.00" and p["fee"]["sufficient"] is True
    u = p["unsigned_transaction"]
    assert u["to"] == SEP_USDT and u["chain_id"] == 11155111 and u["value"] == "0x0"
    assert u["data"] == "0xa9059cbb" + dest[2:].lower().rjust(64, "0") + format(10_500_000, "064x")
    assert "never signs" in p["note"]

    got = (await client.get(f"{T}/{p['intent_id']}", headers=headers)).json()
    assert got["status"] == "CREATED" and got["tx_hash"] is None
    assert got["expected"]["amount_raw"] == "10500000"


async def test_prepare_tron_payload(client, db, chain):
    headers, wid, me = await setup(client, db, "tron-nile", NILE_USDT)
    chain.balances[("tron-nile", NILE_USDT, me)] = 5_000_000
    r = await prepare(
        client, headers, wid, "TCChU6ScbXWfjnTLWj2NnQpWtSwKb1BcP7", "1", NILE_USDT, "tron-nile"
    )
    assert r.status_code == 201, r.text
    u = r.json()["unsigned_transaction"]
    assert u["function_selector"] == "transfer(address,uint256)" and len(u["parameter"]) == 128
    assert u["fee_limit"] == 30_000_000


async def test_prepare_validation(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 5_000_000
    dest = Account.create().address

    async def code(**kw):
        r = await prepare(client, headers, wid, kw.pop("to", dest), **kw)
        return r.status_code, r.json().get("error", {}).get("code")

    assert await code(amount="6") == (422, "insufficient_balance")
    assert await code(amount="1.0000001") == (422, "too_many_decimals")
    assert await code(amount="0") == (422, "invalid_amount")
    assert (await code(amount="1e3"))[0] == 422  # no scientific notation / floats
    bad_checksum = "0x" + dest[2:].swapcase() if dest[2:] != dest[2:].swapcase() else None
    assert await code(to=bad_checksum) == (422, "invalid_address")
    assert await code(to="0x" + "zz" * 20) == (422, "invalid_address")
    assert await code(to=me) == (422, "self_transfer")
    assert await code(to=SEP_USDT) == (422, "invalid_recipient")
    assert await code(token=Account.create().address) == (422, "token_not_approved")
    chain.reject_transfer = "execution reverted: paused"
    assert await code(amount="1") == (422, "transfer_would_fail")


async def test_prepare_requires_verified_owned_wallet(client, db, chain):
    headers, _, _ = await setup(client, db)
    other = await signup(client)
    owid, _ = await verified_wallet(client, other["headers"])
    r = await prepare(client, headers, owid, Account.create().address)
    assert r.status_code == 404  # not my wallet
    # Unverified address (challenge started, never signed).
    acct = Account.create()
    await connect(client, headers, SEP, acct.address)
    n = await db.scalar(text("SELECT count(*) FROM wallets"))
    assert n == 2  # nothing created until ownership is proven


async def test_low_native_balance_warns(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 5_000_000
    chain.native[me] = 1
    p = (await prepare(client, headers, wid, Account.create().address, "1")).json()
    assert p["fee"]["sufficient"] is False and "network fee" in p["warnings"][0]


# -- intent matching ------------------------------------------------------------------------------


async def test_submit_against_intent_must_match(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 50_000_000
    dest = Account.create().address
    intent = (await prepare(client, headers, wid, dest, "10")).json()["intent_id"]

    # The wallet actually sent 1 USDT somewhere else.
    chain.txs[H1] = FakeTx(
        sender=me, transfers=[transfer(SEP_USDT, me, Account.create().address, 1_000_000)]
    )
    b = (await submit(client, headers, wid, intent_id=intent)).json()
    assert b["id"] == intent and b["status"] == "FAILED"
    assert "does not match the prepared transfer" in b["failure_reason"]
    assert statuses(b) == ["CREATED", "PENDING", "FAILED"]

    # The intent can't be reused for another hash.
    r = await submit(client, headers, wid, h=H2, intent_id=intent)
    assert r.status_code == 409 and r.json()["error"]["code"] == "intent_used"


async def test_submit_against_intent_matches(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 50_000_000
    dest = Account.create().address
    intent = (await prepare(client, headers, wid, dest, "10")).json()["intent_id"]
    chain.txs[H1] = FakeTx(
        sender=me,
        transfers=[
            transfer(SEP_USDT, Account.create().address, me, 99, 0),  # unrelated event first
            transfer(SEP_USDT, me, dest, 10_000_000, 1),
        ],
    )
    b = (await submit(client, headers, wid, intent_id=intent)).json()
    assert b["status"] == "CONFIRMED" and b["amount_raw"] == "10000000" and b["to_address"] == dest
    assert len(b["events"]) == 2


async def test_expired_intent(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 50_000_000
    intent = (await prepare(client, headers, wid, Account.create().address, "1")).json()[
        "intent_id"
    ]
    await db.execute(
        text("UPDATE transactions SET intent_expires_at = now() - interval '1 second'")
    )
    await db.commit()
    r = await submit(client, headers, wid, intent_id=intent)
    assert r.status_code == 410 and r.json()["error"]["code"] == "intent_expired"
    stats = await worker.run_once()
    assert stats["expired_intents"] == 1
    got = (await client.get(f"{T}/{intent}", headers=headers)).json()
    assert got["status"] == "DROPPED"


# -- history, filters, audit ----------------------------------------------------------------------


async def test_list_filters_and_paging(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(
        sender=me, transfers=[transfer(SEP_USDT, me, Account.create().address, 1)]
    )
    await submit(client, headers, wid)
    await submit(client, headers, wid, h=H2)  # unknown -> PENDING
    allp = (await client.get(T, headers=headers)).json()
    assert allp["total"] == 2
    pend = (await client.get(T, headers=headers, params={"status": "PENDING"})).json()
    assert pend["total"] == 1 and pend["items"][0]["tx_hash"] == H2
    page = (await client.get(T, headers=headers, params={"limit": 1})).json()
    assert len(page["items"]) == 1 and page["total"] == 2


async def test_status_history_is_append_only(client, db, chain):
    headers, wid, me = await setup(client, db)
    await submit(client, headers, wid)
    import pytest
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError):
        await db.execute(text("UPDATE transaction_status_history SET reason = 'edited'"))
    await db.rollback()


async def test_submission_is_audited(client, db, chain):
    headers, wid, me = await setup(client, db)
    await submit(client, headers, wid)
    actions = (await db.execute(text("SELECT action FROM audit_logs"))).scalars().all()
    assert "transaction.submitted" in actions


async def test_worker_skips_settled_and_recent(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H1] = FakeTx(
        sender=me, final=True, transfers=[transfer(SEP_USDT, me, Account.create().address, 1)]
    )
    await submit(client, headers, wid)  # FINALIZED immediately
    await submit(client, headers, wid, h=H2)  # PENDING, just checked
    stats = await worker.run_once()
    assert stats["checked"] == 0  # finalized is terminal; H2 was checked < interval ago


async def test_resubmitting_another_users_hash_leaks_nothing(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 50_000_000
    dest = Account.create().address
    intent = (await prepare(client, headers, wid, dest, "10")).json()["intent_id"]
    chain.txs[H1] = FakeTx(sender=me, transfers=[transfer(SEP_USDT, me, dest, 10_000_000)])
    await submit(client, headers, wid, intent_id=intent)

    eve = await signup(client)
    ewid, _ = await verified_wallet(client, eve["headers"])
    r = await submit(client, eve["headers"], ewid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "hash_already_submitted"
    assert "expected" not in r.text and dest not in r.text


async def test_recipient_may_resubmit_senders_hash(client, db, chain):
    headers, wid, me = await setup(client, db)
    bob = await signup(client)
    bwid, bob_addr = await verified_wallet(client, bob["headers"])
    chain.txs[H1] = FakeTx(sender=me, transfers=[transfer(SEP_USDT, me, bob_addr, 2_000_000)])
    first = (await submit(client, headers, wid)).json()
    r = await submit(client, bob["headers"], bwid)
    assert r.status_code == 200 and r.json()["id"] == first["id"]
    assert r.json()["direction"] == "incoming"
