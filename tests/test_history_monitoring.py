"""Phase 5: history, health with indexer status, monitoring alerts, admin status, metrics."""

import csv
import io

import httpx
from eth_account import Account
from sqlalchemy import text

from app.core.cache import get_cache
from app.core.config import get_settings
from app.services import indexer_service, monitoring_service
from app.workers import monitor as monitor_worker
from app.workers import verification as verification_worker
from tests.conftest import make_admin, signup
from tests.fake_chain import FakeTx, transfer
from tests.test_transactions import SEP, SEP_USDT, T, setup, submit, verified_wallet

H = ["0x" + f"{i:02x}" * 32 for i in range(1, 12)]


async def admin_headers(client, db):
    a = await signup(client)
    await make_admin(db, a["email"])
    return a["headers"]


async def fresh():
    await get_cache().clear()  # health is cached for 15 s


async def history(client, headers, **params):
    r = await client.get(T, headers=headers, params=params)
    assert r.status_code == 200, r.text
    return r.json()


# -- history --------------------------------------------------------------------------------------


async def seed_history(client, db, chain):
    """incoming (listener), outgoing confirmed, outgoing failed, pending, finalized incoming."""
    headers, wid, me = await setup(client, db)
    other = Account.create().address
    chain.add_transfer(990, H[0], SEP_USDT, other, me, 1_000_000)  # incoming
    await indexer_service.run_pass(SEP)
    await indexer_service.run_pass(SEP)
    chain.txs[H[1]] = FakeTx(sender=me, transfers=[transfer(SEP_USDT, me, other, 2_000_000)])
    await submit(client, headers, wid, h=H[1])  # outgoing CONFIRMED
    chain.txs[H[2]] = FakeTx(sender=me, success=False, failure_reason='=HYPERLINK("x")')
    await submit(client, headers, wid, h=H[2])  # FAILED, hostile reason text
    await submit(client, headers, wid, h=H[3])  # PENDING (unknown to chain)
    chain.txs[H[4]] = FakeTx(
        sender=other, final=True, transfers=[transfer(SEP_USDT, other, me, 5_000_000)]
    )
    await submit(client, headers, wid, h=H[4])  # incoming FINALIZED
    return headers, wid, me


async def test_history_filters(client, db, chain):
    headers, wid, me = await seed_history(client, db, chain)
    assert (await history(client, headers))["total"] == 5

    inc = await history(client, headers, direction="incoming")
    assert {i["tx_hash"] for i in inc["items"]} == {H[0], H[4]}
    out = await history(client, headers, direction="outgoing")
    # The failed attempt keeps its on-chain sender; the never-seen PENDING hash has no parties.
    assert {i["tx_hash"] for i in out["items"]} == {H[1], H[2]}

    multi = await history(client, headers, status="confirmed,FAILED")
    assert {i["status"] for i in multi["items"]} == {"CONFIRMED", "FAILED"} and multi["total"] == 3

    by_token = await history(client, headers, token=SEP_USDT.lower())
    assert by_token["total"] == 3  # failed and pending have no token
    assert (await history(client, headers, network="tron-nile"))["total"] == 0
    assert (await history(client, headers, since="2999-01-01T00:00:00Z"))["total"] == 0
    assert (await history(client, headers, until="2999-01-01T00:00:00Z"))["total"] == 5

    r = await client.get(T, headers=headers, params={"status": "WON"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_status"
    r = await client.get(T, headers=headers, params={"cursor": "not-a-cursor"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_cursor"


async def test_history_by_wallet(client, db, chain):
    headers, wid, me = await setup(client, db)
    wid2, me2 = await verified_wallet(client, headers)
    other = Account.create().address
    chain.add_transfer(990, H[0], SEP_USDT, other, me, 1)
    chain.add_transfer(991, H[1], SEP_USDT, other, me2, 2)
    await indexer_service.run_pass(SEP)
    await indexer_service.run_pass(SEP)
    w1 = await history(client, headers, wallet_id=wid)
    w2 = await history(client, headers, wallet_id=wid2)
    assert [i["tx_hash"] for i in w1["items"]] == [H[0]]
    assert [i["tx_hash"] for i in w2["items"]] == [H[1]]
    stranger = await signup(client)
    swid, _ = await verified_wallet(client, stranger["headers"])
    r = await client.get(T, headers=headers, params={"wallet_id": swid})
    assert r.status_code == 404


async def test_cursor_paging_is_stable(client, db, chain):
    headers, wid, me = await setup(client, db)
    for h in H[:5]:
        await submit(client, headers, wid, h=h)
    page1 = await history(client, headers, limit=2)
    assert len(page1["items"]) == 2 and page1["next_cursor"]
    await submit(client, headers, wid, h=H[9])  # arrives between pages
    page2 = await history(client, headers, limit=2, cursor=page1["next_cursor"])
    page3 = await history(client, headers, limit=2, cursor=page2["next_cursor"])
    assert page3["next_cursor"] is None
    seen = [i["tx_hash"] for p in (page1, page2, page3) for i in p["items"]]
    assert sorted(seen) == sorted(H[:5])  # no duplicates, nothing skipped, newcomer not mixed in


async def test_finality_fields(client, db, chain):
    headers, wid, me = await seed_history(client, db, chain)
    by_hash = {i["tx_hash"]: i for i in (await history(client, headers))["items"]}
    assert by_hash[H[4]]["is_final"] is True and by_hash[H[4]]["status"] == "FINALIZED"
    assert by_hash[H[1]]["is_final"] is False and by_hash[H[1]]["confirmations_required"] == 12
    assert by_hash[H[1]]["finality_mode"] == "finalized_tag"


async def test_csv_export(client, db, chain):
    headers, wid, me = await seed_history(client, db, chain)
    r = await client.get(
        f"{T}/export", headers=headers, params={"status": "FAILED,CONFIRMED,FINALIZED"}
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert len(rows) == 4
    failed = next(x for x in rows if x["status"] == "FAILED")
    assert failed["failure_reason"].startswith("'=")  # spreadsheet formula neutralised
    ok = next(x for x in rows if x["tx_hash"] == H[1])
    assert (
        ok["amount"] == "2.00" and ok["amount_raw"] == "2000000" and ok["direction"] == "outgoing"
    )
    other = await signup(client)
    r = await client.get(f"{T}/export", headers=other["headers"])
    assert len(list(csv.DictReader(io.StringIO(r.text)))) == 0


# -- account: security events and notifications --------------------------------------------------


async def test_security_events(client, db, chain):
    t = await signup(client)
    bad = await client.post(
        "/api/v1/auth/login", json={"email": t["email"], "password": "wrong-pass-123"}
    )
    assert bad.status_code == 401
    await verified_wallet(client, t["headers"])
    other = await signup(client)

    r = await client.get("/api/v1/users/me/security-events", headers=t["headers"])
    events = r.json()["items"]
    actions = [e["action"] for e in events]
    assert "auth.login.success" in actions and "auth.login.failure" in actions
    assert "wallet.ownership.verified" in actions
    fail = next(e for e in events if e["action"] == "auth.login.failure")
    assert fail["details"] == {"reason": "invalid_credentials"}  # no email hash or internals
    logins = (
        await client.get(
            "/api/v1/users/me/security-events",
            headers=t["headers"],
            params={"action": "auth.login"},
        )
    ).json()
    assert {e["action"] for e in logins["items"]} == {"auth.login.success", "auth.login.failure"}
    theirs = (await client.get("/api/v1/users/me/security-events", headers=other["headers"])).json()
    assert all(e["action"] != "wallet.ownership.verified" for e in theirs["items"])


async def test_notifications_feed(client, db, chain):
    headers, wid, me = await setup(client, db)
    chain.txs[H[0]] = FakeTx(
        sender=me, transfers=[transfer(SEP_USDT, me, Account.create().address, 1)]
    )
    await submit(client, headers, wid, h=H[0])
    chain.txs[H[0]].final = True
    from tests.test_transactions import verify

    await verify(client, headers, h=H[0])
    feed = (await client.get("/api/v1/notifications", headers=headers)).json()
    assert feed["unread"] == 2 and [n["type"] for n in feed["items"]] == [
        "transaction.finalized",
        "transaction.confirmed",
    ]
    first = feed["items"][0]
    assert first["read"] is False and first["payload"]["tx_hash"] == H[0]

    other = await signup(client)
    r = await client.post(f"/api/v1/notifications/{first['id']}/read", headers=other["headers"])
    assert r.status_code == 404
    r = await client.post(f"/api/v1/notifications/{first['id']}/read", headers=headers)
    assert r.json()["read"] is True
    unread = (
        await client.get("/api/v1/notifications", headers=headers, params={"unread_only": True})
    ).json()
    assert unread["total"] == 1 and unread["unread"] == 1
    r = await client.post("/api/v1/notifications/read-all", headers=headers)
    assert r.json() == {"marked": 1}
    assert (await client.get("/api/v1/notifications", headers=headers)).json()["unread"] == 0


# -- health with indexer status -------------------------------------------------------------------


async def test_health_reports_indexer(client, db, chain):
    headers, wid, me = await setup(client, db)
    await fresh()
    h = {
        x["network"]: x
        for x in (await client.get("/api/v1/blockchain/health", headers=headers)).json()
    }
    assert h[SEP]["indexer"]["status"] == "not_running" and h[SEP]["status"] == "ok"

    await indexer_service.run_pass(SEP)
    await indexer_service.run_pass(SEP)
    await fresh()
    h = {
        x["network"]: x
        for x in (await client.get("/api/v1/blockchain/health", headers=headers)).json()
    }
    ix = h[SEP]["indexer"]
    assert ix["status"] == "ok" and ix["cursor_block"] == 1000 and ix["lag_blocks"] == 0
    assert ix["last_error"] is None  # never shown publicly

    chain.head = 1100  # 100 blocks * 12 s = 20 min behind
    await fresh()
    h = {
        x["network"]: x
        for x in (await client.get("/api/v1/blockchain/health", headers=headers)).json()
    }
    assert h[SEP]["indexer"]["status"] == "lagging" and h[SEP]["indexer"]["lag_seconds"] == 1200.0

    await db.execute(
        text("UPDATE worker_heartbeats SET last_beat_at = now() - interval '10 minutes'")
    )
    await db.commit()
    await fresh()
    h = {
        x["network"]: x
        for x in (await client.get("/api/v1/blockchain/health", headers=headers)).json()
    }
    assert h[SEP]["indexer"]["status"] == "stalled"


async def test_admin_health_shows_listener_error(client, db, chain):
    await setup(client, db)
    adm = await admin_headers(client, db)
    await indexer_service.run_pass(SEP)
    chain.down.add(SEP)
    await indexer_service.run_pass(SEP)
    chain.down.clear()
    await fresh()
    st = {
        x["network"]: x
        for x in (await client.get("/api/v1/admin/blockchain-status", headers=adm)).json()
    }
    assert "fake: down" in st[SEP]["indexer"]["last_error"] or st[SEP]["indexer"]["last_error"]


# -- monitoring -----------------------------------------------------------------------------------


async def codes(db):
    await fresh()
    cands = await monitoring_service.evaluate(db)
    return {(c.code, c.subject) for c in cands}, cands


async def test_alert_lifecycle(client, db, chain):
    await setup(client, db)
    found, _ = await codes(db)
    assert ("indexer_not_running", SEP) in found
    assert ("worker_not_running", "verification") in found

    await monitor_worker.run_once()
    rows = (
        await db.execute(text("SELECT code, subject FROM system_alerts WHERE resolved_at IS NULL"))
    ).all()
    assert ("indexer_not_running", SEP) in rows

    # Bring everything up: listeners on every enabled network and the workers.
    for net in ("ethereum", SEP, "tron", "tron-nile"):
        await indexer_service.run_pass(net)  # places the cursor 50 blocks back
        await indexer_service.run_pass(net)  # catches up
    await verification_worker.run_once()
    from app.services import reconciliation_service

    await reconciliation_service.run_once()
    await fresh()
    active, opened, resolved = await monitor_worker.run_once()
    left = (
        await db.execute(text("SELECT code, subject FROM system_alerts WHERE resolved_at IS NULL"))
    ).all()
    assert active == 0 and resolved >= 1, left
    hist = (
        await db.execute(
            text(
                "SELECT resolved_at IS NOT NULL FROM system_alerts WHERE code = 'indexer_not_running' "
                "AND subject = :s"
            ),
            {"s": SEP},
        )
    ).scalar()
    assert hist is True  # kept as history


async def test_provider_and_network_alerts(client, db, chain):
    await setup(client, db)
    chain.down.add(SEP)
    found, cands = await codes(db)
    assert ("network_down", SEP) in found
    assert next(c for c in cands if c.code == "network_down").severity == "critical"
    assert cands[0].severity == "critical"  # sorted worst first


async def test_suspicious_login_alert(client, db, chain):
    # The login rate limiter stops a real burst early, so seed the audit trail it would leave.
    from app.services import audit

    for i in range(10):
        audit.record(
            db, "auth.login.failure", reason="invalid_credentials", email_hash="feedfacecafebeef"
        )
        if i < 3:
            audit.record(db, "auth.login.failure", reason="invalid_credentials", email_hash="aaaa")
    await db.commit()
    found, cands = await codes(db)
    hit = [c for c in cands if c.code == "login_failures_account"]
    assert [(c.subject, c.details["count"]) for c in hit] == [("account:feedfacecafebeef", 10)]
    # Real attempts through the API are recorded with a hash, never the address.
    t = await signup(client)
    await client.post("/api/v1/auth/login", json={"email": t["email"], "password": "nope-nope-1"})
    row = (
        await db.execute(
            text(
                "SELECT details FROM audit_logs WHERE action = 'auth.login.failure' "
                "AND actor_user_id IS NOT NULL"
            )
        )
    ).scalar()
    assert t["email"] not in str(row) and len(row["email_hash"]) == 16


async def test_backlog_and_findings_alerts(client, db, chain):
    headers, wid, me = await setup(client, db)
    await submit(client, headers, wid, h=H[0])
    await db.execute(text("UPDATE transactions SET created_at = now() - interval '2 hours'"))
    await db.commit()
    found, _ = await codes(db)
    assert ("verification_backlog", SEP) in found


async def test_alert_webhook(client, db, chain, monkeypatch):
    from pydantic import SecretStr

    sent = []

    def handler(request):
        sent.append((str(request.url), request.read()))
        return httpx.Response(200)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        monitoring_service.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(
        get_settings(), "alert_webhook_url", SecretStr("https://hooks.example.test/T0/abc")
    )
    await setup(client, db)
    await fresh()
    await monitor_worker.run_once()
    assert sent and sent[0][0] == "https://hooks.example.test/T0/abc"
    import json

    body = json.loads(sent[0][1])
    assert body["event"] == "opened" and body["text"].startswith("[")
    assert "abc" not in json.dumps(body)  # the webhook URL (a secret) is never in the payload


# -- admin status, alerts endpoint, metrics, request id -------------------------------------------


async def test_admin_status_and_alerts(client, db, chain):
    headers, wid, me = await setup(client, db)
    adm = await admin_headers(client, db)
    await submit(client, headers, wid, h=H[0])
    await fresh()
    r = await client.post("/api/v1/admin/alerts/evaluate", headers=adm)
    assert r.status_code == 200 and r.json()
    st = (await client.get("/api/v1/admin/status", headers=adm)).json()
    assert st["status"] == "critical"  # listeners not running
    assert st["backlog"]["pending"] == 1 and st["transactions_by_status"]["PENDING"] == 1
    assert {n["network"] for n in st["networks"]} >= {SEP, "bsc"}
    assert any(a["code"] == "indexer_not_running" for a in st["alerts"])
    page = (
        await client.get("/api/v1/admin/alerts", headers=adm, params={"severity": "critical"})
    ).json()
    assert page["total"] >= 1 and all(a["severity"] == "critical" for a in page["items"])
    assert (await client.get("/api/v1/admin/status", headers=headers)).status_code == 403


async def test_metrics_endpoint(client, db, chain, monkeypatch):
    from pydantic import SecretStr

    await setup(client, db)
    assert (await client.get("/metrics")).status_code == 404  # off by default
    monkeypatch.setattr(get_settings(), "metrics_token", SecretStr("m" * 32))
    assert (
        await client.get("/metrics", headers={"Authorization": "Bearer wrong"})
    ).status_code == 401
    await indexer_service.run_pass(SEP)
    await fresh()
    r = await client.get("/metrics", headers={"Authorization": "Bearer " + "m" * 32})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert f'usdt_indexer_lag_blocks{{network="{SEP}"}} 50' in r.text
    assert 'usdt_transactions{status="PENDING"} 0' in r.text
    assert "# TYPE usdt_alerts_active gauge" in r.text


async def test_request_id(client):
    r = await client.get("/health/live")
    assert len(r.headers["x-request-id"]) == 32
    r = await client.get("/health/live", headers={"X-Request-ID": "mobile-abc-123456"})
    assert r.headers["x-request-id"] == "mobile-abc-123456"
    r = await client.get("/health/live", headers={"X-Request-ID": "bad id\nwith newline"})
    assert r.headers["x-request-id"] != "bad id\nwith newline"


async def test_summary_sums_repeated_transfers_to_wallet(client, db, chain):
    """Two approved transfers from the same sender to the wallet in one tx: the summary is the
    total, each event stays separate, and a transfer to someone else is not counted."""
    headers, wid, me = await setup(client, db)
    other, third = Account.create().address, Account.create().address
    chain.add_transfer(990, H[5], SEP_USDT, other, me, 1_500_000, index=0)
    chain.add_transfer(990, H[5], SEP_USDT, other, me, 2_250_000, index=1)
    chain.add_transfer(990, H[5], SEP_USDT, other, third, 9_000_000, index=2)
    await indexer_service.run_pass(SEP)
    await indexer_service.run_pass(SEP)
    items = (await history(client, headers))["items"]
    tx = next(i for i in items if i["tx_hash"] == H[5])
    assert tx["direction"] == "incoming"
    assert tx["amount_raw"] == "3750000"
    assert tx["amount"] == "3.75"
    r = await client.get(f"{T}/{tx['id']}", headers=headers)
    assert r.status_code == 200, r.text
    assert [e["amount_raw"] for e in r.json()["events"]] == ["1500000", "2250000", "9000000"]


async def test_submitted_multi_transfer_sums_wallet_transfers(client, db, chain):
    headers, wid, me = await setup(client, db)
    other = Account.create().address
    chain.txs[H[6]] = FakeTx(
        sender=other,
        transfers=[
            transfer(SEP_USDT, other, me, 100, index=0),
            transfer(SEP_USDT, other, me, 23, index=1),
        ],
    )
    r = await submit(client, headers, wid, h=H[6])
    assert r.status_code in (200, 201), r.text
    assert r.json()["amount_raw"] == "123"
