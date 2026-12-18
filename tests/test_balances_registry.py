from eth_account import Account
from sqlalchemy import text

from app.chains.types import TokenMetadata
from tests.conftest import enable_token, make_admin, signup
from tests.test_chains import tron_sign

SEP_USDT = "0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0"
NILE_USDT = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
ETH_USDT = "0xdAC17F958D2ee523a2206206994597C13D831ec7"


async def test_balance_from_chain_with_full_context(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    holder = Account.create().address
    chain.balances[("ethereum-sepolia", SEP_USDT, holder)] = 250_000_000
    r = await client.get(
        f"/api/v1/balances/ethereum-sepolia/{holder.lower()}", headers=t["headers"]
    )
    assert r.status_code == 200, r.text
    [b] = r.json()
    assert b["balance"] == "250.00" and b["balance_raw"] == "250000000" and b["decimals"] == 6
    assert b["wallet_address"] == holder and b["chain_id"] == 11155111
    assert b["token_contract"] == SEP_USDT and b["token_classification"] == "test_token"
    assert b["block_number"] == 1000 and b["source"] == "blockchain" and b["commitment"] == "latest"
    assert b["cached"] is False and b["provider"] == "fake-rpc.test"


async def test_final_commitment(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    r = await client.get(
        f"/api/v1/balances/ethereum-sepolia/{Account.create().address}",
        headers=t["headers"],
        params={"commitment": "final"},
    )
    assert r.json()[0]["block_number"] == 980 and r.json()[0]["commitment"] == "final"


async def test_no_approved_tokens_means_no_balances(client, chain):
    t = await signup(client)
    r = await client.get(
        f"/api/v1/balances/ethereum-sepolia/{Account.create().address}", headers=t["headers"]
    )
    assert r.status_code == 200 and r.json() == []
    assert chain.reads == 0  # nothing is read for tokens that aren't approved


async def test_unapproved_contract_rejected(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    fake_usdt = Account.create().address  # a look-alike "USDT" contract
    r = await client.get(
        f"/api/v1/balances/ethereum-sepolia/{Account.create().address}",
        headers=t["headers"],
        params={"token": fake_usdt},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "token_not_approved"
    # Approved token on the wrong network is also rejected.
    r = await client.get(
        f"/api/v1/balances/ethereum/{Account.create().address}",
        headers=t["headers"],
        params={"token": SEP_USDT},
    )
    assert r.json()["error"]["code"] == "token_not_approved"


async def test_decimals_mismatch_withholds_balance(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    chain.decimals[SEP_USDT] = 18
    r = await client.get(
        f"/api/v1/balances/ethereum-sepolia/{Account.create().address}", headers=t["headers"]
    )
    assert r.status_code == 502 and r.json()["error"]["code"] == "token_misconfigured"


async def test_chain_down_returns_503_not_a_guess(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    chain.down.add("ethereum-sepolia")
    r = await client.get(
        f"/api/v1/balances/ethereum-sepolia/{Account.create().address}", headers=t["headers"]
    )
    assert r.status_code == 503 and r.json()["error"]["code"] == "chain_unavailable"


async def test_cache_and_refresh(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    url = f"/api/v1/balances/ethereum-sepolia/{Account.create().address}"
    assert (await client.get(url, headers=t["headers"])).json()[0]["cached"] is False
    assert (await client.get(url, headers=t["headers"])).json()[0]["cached"] is True
    assert chain.reads == 1
    r = await client.get(url, headers=t["headers"], params={"refresh": True})
    assert r.json()[0]["cached"] is False and chain.reads == 2


async def test_invalid_address_and_network(client, chain):
    t = await signup(client)
    r = await client.get("/api/v1/balances/ethereum/0x1234", headers=t["headers"])
    assert r.json()["error"]["code"] == "invalid_address"
    r = await client.get(f"/api/v1/balances/bsc/{Account.create().address}", headers=t["headers"])
    assert r.json()["error"]["code"] == "unsupported_network"
    r = await client.get(f"/api/v1/balances/ethereum/{Account.create().address}")
    assert r.status_code == 401


async def test_wallet_balances_isolate_a_failing_network(client, db, chain):
    t = await signup(client)
    await enable_token(db, SEP_USDT)
    await enable_token(db, NILE_USDT)
    eth = Account.create().address
    trx, _ = tron_sign(Account.create().key, "x")
    w = (
        await client.post(
            "/api/v1/wallets",
            headers=t["headers"],
            json={
                "wallet_type": "created",
                "addresses": [
                    {"network": "ethereum-sepolia", "address": eth},
                    {"network": "tron-nile", "address": trx},
                ],
            },
        )
    ).json()
    chain.balances[("tron-nile", NILE_USDT, trx)] = 5_500_000
    chain.down.add("ethereum-sepolia")
    r = await client.get(f"/api/v1/wallets/{w['id']}/balances", headers=t["headers"])
    assert r.status_code == 200
    by_net = {a["network"]: a for a in r.json()["addresses"]}
    assert by_net["ethereum-sepolia"]["error"]["code"] == "chain_unavailable"
    assert by_net["ethereum-sepolia"]["balances"] == []
    assert by_net["tron-nile"]["balances"][0]["balance"] == "5.50"
    other = await signup(client)
    assert (
        await client.get(f"/api/v1/wallets/{w['id']}/balances", headers=other["headers"])
    ).status_code == 404


# -- registry admin flow -------------------------------------------------------------------------


async def admin(client, db):
    t = await signup(client, "registry-admin@example.com")
    await make_admin(db, "registry-admin@example.com")
    return t


async def test_full_registry_lifecycle(client, db, chain):
    a = await admin(client, db)
    new_token = Account.create().address
    chain.metadata[new_token] = TokenMetadata("USDT", "Tether USD", 6)
    r = await client.post(
        "/api/v1/admin/tokens",
        headers=a["headers"],
        json={
            "network": "ethereum-sepolia",
            "contract_address": new_token.lower(),
            "classification": "test_token",
            "issuer": "Our own test deployment",
        },
    )
    assert r.status_code == 201, r.text
    tok = r.json()
    assert tok["contract_address"] == new_token and tok["decimals"] == 6 and not tok["enabled"]
    tid = tok["id"]

    r = await client.post(f"/api/v1/admin/tokens/{tid}/enable", headers=a["headers"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "token_not_verified"

    verify = {
        "verification_source": "Deployed by us; explorer page checked",
        "expected_decimals": 18,
    }
    r = await client.post(f"/api/v1/admin/tokens/{tid}/verify", headers=a["headers"], json=verify)
    assert r.status_code == 422 and r.json()["error"]["details"]["onchain"] == 6

    verify["expected_decimals"] = 6
    r = await client.post(f"/api/v1/admin/tokens/{tid}/verify", headers=a["headers"], json=verify)
    assert r.status_code == 200 and r.json()["verified_at"]
    r = await client.post(f"/api/v1/admin/tokens/{tid}/enable", headers=a["headers"])
    assert r.json()["enabled"] is True
    assert new_token in [x["contract_address"] for x in (await client.get("/api/v1/tokens")).json()]

    r = await client.post(f"/api/v1/admin/tokens/{tid}/disable", headers=a["headers"])
    assert r.json()["enabled"] is False
    assert new_token not in [
        x["contract_address"] for x in (await client.get("/api/v1/tokens")).json()
    ]

    actions = [
        row[0]
        for row in (
            await db.execute(
                text(
                    "SELECT action FROM audit_logs WHERE action LIKE 'registry.%' ORDER BY created_at"
                )
            )
        ).all()
    ]
    assert actions == [
        "registry.token.added",
        "registry.token.verify_failed",
        "registry.token.verified",
        "registry.token.enabled",
        "registry.token.disabled",
    ]


async def test_registry_guards(client, db, chain):
    a = await admin(client, db)
    addr = Account.create().address
    chain.metadata[addr] = TokenMetadata("USDT", "Tether USD", 6)
    base = {"contract_address": addr, "issuer": "x issuer"}
    r = await client.post(
        "/api/v1/admin/tokens",
        headers=a["headers"],
        json={**base, "network": "ethereum-sepolia", "classification": "tether_issued"},
    )
    assert r.json()["error"]["code"] == "invalid_classification"  # testnet can't be Tether-issued
    r = await client.post(
        "/api/v1/admin/tokens",
        headers=a["headers"],
        json={**base, "network": "ethereum", "classification": "test_token"},
    )
    assert r.json()["error"]["code"] == "invalid_classification"
    r = await client.post(
        "/api/v1/admin/tokens",
        headers=a["headers"],
        json={
            "network": "ethereum-sepolia",
            "contract_address": Account.create().address,
            "classification": "test_token",
            "issuer": "nobody",
        },
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_a_token"
    r = await client.post(
        "/api/v1/admin/tokens",
        headers=a["headers"],
        json={
            "network": "ethereum",
            "contract_address": ETH_USDT,
            "classification": "tether_issued",
            "issuer": "Tether",
        },
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "token_exists"
    user = await signup(client)
    r = await client.post(
        "/api/v1/admin/tokens",
        headers=user["headers"],
        json={
            "network": "ethereum",
            "contract_address": addr,
            "classification": "tether_issued",
            "issuer": "x",
        },
    )
    assert r.status_code == 403


async def test_health_endpoints(client, db, chain):
    t = await signup(client)
    chain.down.add("tron-nile")
    r = await client.get("/api/v1/blockchain/health", headers=t["headers"])
    assert r.status_code == 200
    by = {h["network"]: h for h in r.json()}
    assert set(by) == {"ethereum", "ethereum-sepolia", "tron", "tron-nile"}
    assert by["ethereum"]["status"] == "ok" and by["ethereum"]["finality_lag_blocks"] == 20
    assert by["tron-nile"]["status"] == "down" and by["ethereum"]["providers"] is None
    a = await admin(client, db)
    r = await client.get("/api/v1/admin/blockchain-status", headers=a["headers"])
    by = {h["network"]: h for h in r.json()}
    assert by["bsc"]["status"] == "disabled"
    assert by["ethereum"]["providers"][0]["host"] == "fake-rpc.test"
    assert (
        await client.get("/api/v1/admin/blockchain-status", headers=t["headers"])
    ).status_code == 403
