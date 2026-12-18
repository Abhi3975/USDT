"""Phase 4: listeners, reorg rollback, replay, reconciliation, idempotency (spec §6, §11)."""

from eth_account import Account
from sqlalchemy import select, text

from app.db.session import get_sessionmaker
from app.models import IndexerCursor
from app.services import indexer_service, reconciliation_service
from app.workers import listener as listener_worker
from tests.conftest import enable_token, make_admin, signup
from tests.test_transactions import SEP, SEP_USDT, T, prepare, setup, verified_wallet

H1 = "0x" + "c1" * 32
H2 = "0x" + "c2" * 32
H3 = "0x" + "c3" * 32


async def run(network=SEP):
    return await indexer_service.run_pass(network)


async def cursor_at(db) -> int:
    await db.commit()
    return await db.scalar(
        text(
            "SELECT c.last_block_number FROM indexer_cursors c JOIN blockchain_networks n "
            "ON n.id = c.network_id WHERE n.key = 'ethereum-sepolia'"
        )
    )


async def count(db, table: str) -> int:
    await db.commit()
    return await db.scalar(text(f"SELECT count(*) FROM {table}"))


# -- listener basics ------------------------------------------------------------------------------


async def test_listener_finds_incoming_transfer_and_verifies_it(client, db, chain):
    headers, wid, me = await setup(client, db)
    payer = Account.create().address
    chain.add_transfer(990, H1, SEP_USDT, payer, me, 25_000_000)

    r = await run()
    assert r.action == "started" and r.to_block == 950  # head 1000 - lookback 50
    r = await run()
    assert r.action == "scanned" and (r.from_block, r.to_block) == (951, 1000)
    assert r.transfers == 1 and r.new_transactions == 1 and r.verified == 1 and r.lag == 0

    items = (await client.get(T, headers=headers)).json()["items"]
    [tx] = items
    assert tx["status"] == "CONFIRMED" and tx["direction"] == "incoming"
    assert tx["amount"] == "25.00" and tx["from_address"] == payer
    detail = (await client.get(f"{T}/{tx['id']}", headers=headers)).json()
    assert detail["history"][0]["reason"] == "detected by listener in block 990"

    assert (await run()).action == "idle"  # nothing new
    assert await cursor_at(db) == 1000


async def test_listener_ignores_unwatched_and_unapproved(client, db, chain):
    headers, wid, me = await setup(client, db)
    a, b = Account.create().address, Account.create().address
    chain.add_transfer(960, H1, SEP_USDT, a, b, 1)  # not our address
    chain.add_transfer(961, H2, Account.create().address, a, me, 1)  # look-alike token
    await run()
    r = await run()
    assert r.transfers == 0 and await count(db, "transactions") == 0


async def test_unverified_address_is_not_watched_or_visible(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    victim = Account.create().address  # someone else's address
    r = await client.post(
        "/api/v1/wallets",
        headers=t["headers"],
        json={"wallet_type": "connected", "addresses": [{"network": SEP, "address": victim}]},
    )
    assert r.status_code == 201, r.text
    chain.add_transfer(970, H1, SEP_USDT, Account.create().address, victim, 5)
    await run()
    assert (await run()).transfers == 0
    assert (await client.get(T, headers=t["headers"])).json()["total"] == 0


async def test_processing_is_idempotent(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.add_transfer(990, H1, SEP_USDT, Account.create().address, me, 7, index=0)
    chain.add_transfer(990, H1, SEP_USDT, Account.create().address, me, 8, index=1)
    await run()
    await run()
    # Replaying the same range again creates nothing new.
    rep = await indexer_service.replay(SEP, 951, 1000)
    assert rep.transfers == 2 and rep.new_transactions == 0
    assert await count(db, "transactions") == 1 and await count(db, "transaction_events") == 2


async def test_dropped_transaction_mined_later_is_revived(client, db, chain):
    headers, wid, me = await setup(client, db)
    from tests.test_transactions import submit

    await submit(client, headers, wid, h=H1)  # chain has never seen it
    await db.execute(text("UPDATE transactions SET submitted_at = now() - interval '3 hours'"))
    await db.commit()
    from tests.test_transactions import verify

    assert (await verify(client, headers, h=H1)).json()["status"] == "DROPPED"
    await run()
    chain.add_transfer(995, H1, SEP_USDT, me, Account.create().address, 3)
    r = await run()
    assert r.verified == 1
    assert (await verify(client, headers, h=H1)).json()["status"] == "CONFIRMED"


# -- outages: resume from the persisted cursor (spec §11 "RPC outage") ---------------------------


async def test_outage_resumes_from_cursor(client, db, chain):
    headers, wid, me = await setup(client, db)
    await run()
    await run()  # cursor at 1000
    chain.down.add(SEP)
    chain.head = 1040
    chain.add_transfer(1020, H1, SEP_USDT, Account.create().address, me, 9)
    r = await run()
    assert r.action == "error" and await cursor_at(db) == 1000  # nothing skipped, nothing faked
    assert await count(db, "transactions") == 0

    chain.down.clear()
    r = await run()
    assert (r.from_block, r.to_block, r.transfers) == (1001, 1040, 1)
    assert (await client.get(T, headers=headers)).json()["items"][0]["status"] == "CONFIRMED"


async def test_large_backlog_is_chunked(client, db, chain, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "evm_blocks_per_pass", 20)
    headers, wid, me = await setup(client, db)
    await run()  # 950
    r = await run()
    assert (r.from_block, r.to_block, r.lag) == (951, 970, 30)
    out = await listener_worker.run_once(SEP)
    assert out[0].to_block == 990


async def test_second_listener_skips_locked_network(client, db, chain):
    await setup(client, db)
    await run()
    async with get_sessionmaker()() as other:
        await other.execute(select(IndexerCursor).with_for_update())  # another process holds it
        assert (await run()).action == "locked"
        await other.rollback()
    assert (await run()).action == "scanned"


# -- reorgs (spec §11 "Reorganisation") -----------------------------------------------------------


async def test_reorg_rolls_back_and_replays(client, db, chain):
    headers, wid, me = await setup(client, db)
    payer = Account.create().address
    chain.add_transfer(990, H1, SEP_USDT, payer, me, 11_000_000)
    await run()
    await run()
    [tx] = (await client.get(T, headers=headers)).json()["items"]
    assert tx["status"] == "CONFIRMED" and tx["block_number"] == 990

    chain.reorg(985)  # blocks 985.. replaced; the transfer is gone from the canonical chain
    r = await run()
    assert r.action == "reorg" and r.to_block == 950 and r.reorg_depth == 50
    got = (await client.get(f"{T}/{tx['id']}", headers=headers)).json()
    assert got["status"] == "PENDING" and got["block_number"] is None
    assert got["events"][0]["removed"] is True
    assert "reorg" in got["history"][-1]["reason"]
    assert await cursor_at(db) == 950

    # The same transaction is included again in the new fork, at a different height.
    chain.add_transfer(992, H1, SEP_USDT, payer, me, 11_000_000)
    r = await run()
    assert r.action == "scanned" and r.verified == 1
    got = (await client.get(f"{T}/{tx['id']}", headers=headers)).json()
    assert got["status"] == "CONFIRMED" and got["block_number"] == 992
    assert got["block_hash"] == chain.hash(992)
    assert [e["removed"] for e in got["events"]] == [False]
    actions = (await db.execute(text("SELECT action FROM audit_logs"))).scalars().all()
    assert "indexer.reorg" in actions


async def test_reorg_ancestor_is_newest_matching_block(client, db, chain, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "evm_blocks_per_pass", 10)
    headers, wid, me = await setup(client, db)
    await run()
    for _ in range(5):
        await run()  # cursor 1000, stored ends at 960, 970, ... 1000
    chain.reorg(995)
    r = await run()
    assert r.action == "reorg" and r.to_block == 990 and r.reorg_depth == 10


async def test_reorg_never_rewrites_finalized(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.add_transfer(990, H1, SEP_USDT, Account.create().address, me, 1, final=True)
    await run()
    await run()
    [tx] = (await client.get(T, headers=headers)).json()["items"]
    assert tx["status"] == "FINALIZED"
    chain.reorg(985)
    await run()
    got = (await client.get(f"{T}/{tx['id']}", headers=headers)).json()
    assert got["status"] == "FINALIZED" and got["block_number"] == 990
    actions = (await db.execute(text("SELECT action FROM audit_logs"))).scalars().all()
    assert "indexer.finality_violation" in actions


# -- reconciliation -------------------------------------------------------------------------------


async def advance(chain, to_head):
    chain.head = to_head
    for _ in range(100):
        r = await run()
        if r.action != "scanned" or not r.lag:
            break


async def test_reconciliation_baseline_then_ok(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 100
    await run()
    await run()
    [o] = await reconciliation_service.run_once()
    assert o.result == "baseline" and o.to_block == 980

    chain.add_transfer(1010, H1, SEP_USDT, Account.create().address, me, 40)
    chain.balances[(SEP, SEP_USDT, me)] = 140
    await advance(chain, 1100)
    [o] = await reconciliation_service.run_once()
    assert o.result == "ok" and o.chain_delta == 40 == o.indexed_delta
    assert (o.from_block, o.to_block) == (981, 1080)


async def test_reconciliation_repairs_a_missed_transfer(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 0
    await run()
    await run()
    await reconciliation_service.run_once()  # baseline at 980
    await advance(chain, 1100)
    # A transfer the listener never saw (e.g. a provider dropped a log) in an already-scanned block.
    chain.add_transfer(1050, H1, SEP_USDT, Account.create().address, me, 70)
    chain.balances[(SEP, SEP_USDT, me)] = 70
    [o] = await reconciliation_service.run_once()
    assert o.result == "repaired" and o.indexed_delta == 70
    [tx] = (await client.get(T, headers=headers)).json()["items"]
    assert tx["status"] == "CONFIRMED" and tx["amount_raw"] == "70"
    actions = (await db.execute(text("SELECT action FROM audit_logs"))).scalars().all()
    assert "reconciliation.repaired" in actions


async def test_reconciliation_flags_unexplained_change(client, db, chain):
    headers, wid, me = await setup(client, db)
    admin = await signup(client)
    await make_admin(db, admin["email"])
    chain.balances[(SEP, SEP_USDT, me)] = 500
    await run()
    await run()
    await reconciliation_service.run_once()
    await advance(chain, 1100)
    chain.balances[(SEP, SEP_USDT, me)] = 0  # balance wiped with no Transfer event
    [o] = await reconciliation_service.run_once()
    assert o.result == "mismatch" and o.chain_delta == -500 and o.indexed_delta == 0

    page = (
        await client.get("/api/v1/admin/reconciliation/findings", headers=admin["headers"])
    ).json()
    [f] = page["items"]
    assert f["kind"] == "unexplained" and f["chain_delta_raw"] == "-500" and f["status"] == "open"
    r = await client.post(
        f"/api/v1/admin/reconciliation/findings/{f['id']}/resolve",
        headers=admin["headers"],
        json={"note": "issuer blacklist burn, checked"},
    )
    assert r.status_code == 200 and r.json()["status"] == "resolved"
    # The next cycle starts from the new snapshot, so it isn't reported again.
    await advance(chain, 1120)
    [o] = await reconciliation_service.run_once()
    assert o.result == "ok"


async def test_reconciliation_waits_for_indexer(client, db, chain):
    headers, wid, me = await setup(client, db)
    [o] = await reconciliation_service.run_once()  # no cursor yet
    assert o.result == "indexer_behind"


async def test_reconciliation_replay_cap(client, db, chain, monkeypatch):
    from app.core.config import get_settings

    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 1
    await run()
    await run()
    await reconciliation_service.run_once()
    await advance(chain, 1100)
    monkeypatch.setattr(get_settings(), "reconcile_max_replay_blocks_evm", 10)
    chain.balances[(SEP, SEP_USDT, me)] = 2
    [o] = await reconciliation_service.run_once()
    assert o.result == "replay_too_large"


# -- admin ----------------------------------------------------------------------------------------


async def test_admin_indexers_and_replay(client, db, chain):
    headers, wid, me = await setup(client, db)
    admin = await signup(client)
    await make_admin(db, admin["email"])
    await run()
    await run()
    [ix] = (await client.get("/api/v1/admin/indexers", headers=admin["headers"])).json()
    assert (
        ix["network"] == SEP and ix["last_block_number"] == 1000 and ix["stored_block_hashes"] >= 2
    )

    chain.add_transfer(960, H3, SEP_USDT, Account.create().address, me, 4)  # missed earlier
    r = await client.post(
        f"/api/v1/admin/indexers/{SEP}/replay",
        headers=admin["headers"],
        json={"from_block": 951, "to_block": 1000, "address": me.lower()},
    )
    assert r.status_code == 200, r.text
    assert r.json()["new_transactions"] == 1 and r.json()["verified"] == 1
    r = await client.post(
        f"/api/v1/admin/indexers/{SEP}/replay",
        headers=admin["headers"],
        json={"from_block": 0, "to_block": 100_000},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "range_too_large"
    assert (await client.get("/api/v1/admin/indexers", headers=headers)).status_code == 403


# -- Idempotency-Key on prepare -------------------------------------------------------------------


async def test_prepare_idempotency_key(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.balances[(SEP, SEP_USDT, me)] = 50_000_000
    dest = Account.create().address
    h = {**headers, "Idempotency-Key": "send-2026-12-19-0001"}
    a = await client.post(
        f"{T}/prepare",
        headers=h,
        json={
            "network": SEP,
            "wallet_id": wid,
            "token_contract": SEP_USDT,
            "to_address": dest,
            "amount": "5",
        },
    )
    b = await client.post(
        f"{T}/prepare",
        headers=h,
        json={
            "network": SEP,
            "wallet_id": wid,
            "token_contract": SEP_USDT,
            "to_address": dest,
            "amount": "5",
        },
    )
    assert a.status_code == 201 and b.status_code == 201
    assert a.json() == b.json()
    assert await count(db, "transactions") == 1
    c = await client.post(
        f"{T}/prepare",
        headers=h,
        json={
            "network": SEP,
            "wallet_id": wid,
            "token_contract": SEP_USDT,
            "to_address": dest,
            "amount": "6",
        },
    )
    assert c.status_code == 422 and c.json()["error"]["code"] == "idempotency_key_reused"
    # Without a key, every call is a new intent.
    await prepare(client, headers, wid, dest, "5")
    assert await count(db, "transactions") == 2
    # Keys are per user.
    other = await signup(client)
    owid, oaddr = await verified_wallet(client, other["headers"])
    chain.balances[(SEP, SEP_USDT, oaddr)] = 50_000_000
    d = await client.post(
        f"{T}/prepare",
        headers={**other["headers"], "Idempotency-Key": h["Idempotency-Key"]},
        json={
            "network": SEP,
            "wallet_id": owid,
            "token_contract": SEP_USDT,
            "to_address": dest,
            "amount": "5",
        },
    )
    assert d.status_code == 201 and d.json()["intent_id"] != a.json()["intent_id"]
