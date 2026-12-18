import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import make_admin, signup


async def test_networks_lists_only_enabled(client):
    r = await client.get("/api/v1/networks")
    assert r.status_code == 200
    keys = {n["key"] for n in r.json()}
    assert keys == {"ethereum", "ethereum-sepolia", "tron", "tron-nile"}  # BSC awaits approval
    eth = next(n for n in r.json() if n["key"] == "ethereum")
    assert eth["chain_id"] == 1 and eth["finality_mode"] == "finalized_tag"
    tron = next(n for n in r.json() if n["key"] == "tron")
    assert tron["finality_mode"] == "solidified" and tron["chain_id"] is None


async def test_unverified_tokens_are_not_served(client):
    assert (await client.get("/api/v1/tokens")).json() == []


async def test_database_refuses_to_enable_unverified_token(db):
    with pytest.raises(IntegrityError, match="enabled_requires_verification"):
        await db.execute(text("UPDATE token_registry SET enabled = true"))
    await db.rollback()


async def test_verified_token_is_served_with_classification(client, db):
    await db.execute(
        text(
            "UPDATE token_registry SET verified_at = now(), verification_source = 'test fixture', enabled = true "
            "WHERE contract_address = 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t'"
        )
    )
    await db.commit()
    [tok] = (await client.get("/api/v1/tokens")).json()
    assert tok["network"] == "tron" and tok["decimals"] == 6
    assert tok["classification"] == "tether_issued" and tok["issuer"] == "Tether"
    assert (await client.get("/api/v1/tokens", params={"network": "ethereum"})).json() == []


async def test_bsc_token_on_disabled_network_never_served(client, db):
    await db.execute(
        text(
            "UPDATE token_registry SET verified_at = now(), verification_source = 'test', enabled = true "
            "WHERE classification = 'bridged_pegged'"
        )
    )
    await db.commit()
    assert (await client.get("/api/v1/tokens")).json() == []


async def test_admin_endpoints_require_admin(client, db):
    t = await signup(client)
    for path in ["/api/v1/admin/audit-logs", "/api/v1/admin/tokens", "/api/v1/admin/networks"]:
        assert (await client.get(path)).status_code == 401
        r = await client.get(path, headers=t["headers"])
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"


async def test_admin_sees_full_registry_and_audit_trail(client, db):
    t = await signup(client, "root@example.com")
    await make_admin(db, "root@example.com")
    tokens = (await client.get("/api/v1/admin/tokens", headers=t["headers"])).json()
    bsc = next(x for x in tokens if x["network"] == "bsc")
    assert bsc["classification"] == "bridged_pegged" and "NOT by Tether" in bsc["notes"]
    assert bsc["decimals"] == 18 and not bsc["enabled"]
    nets = (await client.get("/api/v1/admin/networks", headers=t["headers"])).json()
    assert len(nets) == 6

    page = (
        await client.get(
            "/api/v1/admin/audit-logs", headers=t["headers"], params={"action": "auth.", "limit": 1}
        )
    ).json()
    assert page["total"] == 2 and len(page["items"]) == 1  # register + login
    assert page["items"][0]["action"] == "auth.login.success"
    assert page["items"][0]["ip_address"] == "127.0.0.1"


async def test_pagination_bounds(client, db):
    t = await signup(client, "root2@example.com")
    await make_admin(db, "root2@example.com")
    r = await client.get("/api/v1/admin/audit-logs", headers=t["headers"], params={"limit": 1000})
    assert r.status_code == 422


@pytest.mark.parametrize("table", ["audit_logs", "transaction_status_history"])
async def test_append_only_tables(client, db, table):
    await signup(client)  # creates audit rows
    if table == "transaction_status_history":
        await db.execute(
            text(
                "INSERT INTO transactions (id, network_id, tx_hash, status, confirmations) "
                "SELECT gen_random_uuid(), id, '0xabc', 'PENDING', 0 FROM blockchain_networks WHERE key='ethereum'"
            )
        )
        await db.execute(
            text(
                "INSERT INTO transaction_status_history (id, transaction_id, to_status) "
                "SELECT gen_random_uuid(), id, 'PENDING' FROM transactions"
            )
        )
        await db.commit()
    for stmt in [f"UPDATE {table} SET created_at = now()", f"DELETE FROM {table}"]:
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(text(stmt))
        await db.rollback()


async def test_duplicate_transfer_event_rejected_by_db(db):
    await db.execute(
        text(
            "UPDATE token_registry SET verified_at = now(), verification_source = 't', enabled = true"
        )
    )
    await db.execute(
        text(
            "INSERT INTO transactions (id, network_id, tx_hash, status, confirmations) "
            "SELECT gen_random_uuid(), id, '0xdead', 'CONFIRMED', 3 FROM blockchain_networks WHERE key='ethereum'"
        )
    )
    insert = text(
        "INSERT INTO transaction_events (id, transaction_id, network_id, token_id, tx_hash, log_index, "
        "contract_address, from_address, to_address, amount_raw, block_number, block_hash) "
        "SELECT gen_random_uuid(), t.id, t.network_id, r.id, t.tx_hash, 7, r.contract_address, '0xa', '0xb', "
        "115792089237316195423570985008687907853269984665640564039457584007913129639935, 1, '0xh' "
        "FROM transactions t JOIN token_registry r ON r.network_id = t.network_id"
    )
    await db.execute(insert)  # max uint256 fits in NUMERIC(78,0)
    await db.commit()
    with pytest.raises(IntegrityError, match="uq_transaction_events_identity"):
        await db.execute(insert)
    await db.rollback()


async def test_health(client):
    assert (await client.get("/health/live")).json() == {"status": "ok"}
    assert (await client.get("/health/ready")).json()["database"] == "ok"


async def test_unknown_route_uses_error_shape(client):
    r = await client.get("/api/v1/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
