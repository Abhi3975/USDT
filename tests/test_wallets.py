from eth_account import Account
from eth_account.messages import encode_defunct
from sqlalchemy import text

from tests.conftest import signup
from tests.test_chains import tron_sign

W = "/api/v1/wallets"


def evm_sign(acct, message: str) -> str:
    return "0x" + Account.sign_message(encode_defunct(text=message), acct.key).signature.hex()


async def connect(client, headers, network, address, **extra):
    return await client.post(
        f"{W}/connect", headers=headers, json={"network": network, "address": address, **extra}
    )


async def test_evm_connect_and_verify(client):
    t = await signup(client)
    acct = Account.create()
    r = await connect(
        client, t["headers"], "ethereum-sepolia", acct.address.lower(), label="MetaMask"
    )
    assert r.status_code == 201, r.text
    ch = r.json()
    assert ch["address"] == acct.address  # checksummed
    assert ch["signing_method"] == "eip191_personal_sign"
    msg = ch["message"]
    assert msg.startswith("wallet.test wants you to prove you own this wallet address.")
    assert acct.address in msg and "cannot move funds" in msg and "URI: https://wallet.test" in msg

    r = await client.post(
        f"{W}/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": evm_sign(acct, msg)},
    )
    assert r.status_code == 200, r.text
    w = r.json()
    assert w["wallet_type"] == "connected" and w["label"] == "MetaMask"
    [a] = w["addresses"]
    assert a["network"] == "ethereum-sepolia" and a["address"] == acct.address
    assert (
        a["verification_status"] == "verified"
        and a["verification_method"] == "eip191_personal_sign"
    )

    listed = (await client.get(W, headers=t["headers"])).json()
    assert [x["id"] for x in listed] == [w["id"]]


async def test_tron_connect_and_verify(client):
    t = await signup(client)
    acct = Account.create()
    address, _ = tron_sign(acct.key, "x")
    r = await connect(
        client, t["headers"], "tron-nile", address, wallet_type="created", provider="in_app"
    )
    ch = r.json()
    assert ch["signing_method"] == "tron_sign_message_v2"
    _, sig = tron_sign(acct.key, ch["message"])
    r = await client.post(
        f"{W}/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": sig},
    )
    assert r.status_code == 200, r.text
    w = r.json()
    assert w["wallet_type"] == "created" and w["addresses"][0]["address"] == address


async def test_wrong_signer_then_lockout(client):
    t = await signup(client)
    owner, attacker = Account.create(), Account.create()
    ch = (await connect(client, t["headers"], "ethereum", owner.address)).json()
    bad = {"challenge_id": ch["challenge_id"], "signature": evm_sign(attacker, ch["message"])}
    for i in range(5):
        r = await client.post(f"{W}/verify-ownership", headers=t["headers"], json=bad)
        assert r.status_code == 400
        assert r.json()["error"]["details"]["attempts_left"] == 4 - i
    # Even the real owner is locked out of this challenge now and must request a new one.
    good = {"challenge_id": ch["challenge_id"], "signature": evm_sign(owner, ch["message"])}
    r = await client.post(f"{W}/verify-ownership", headers=t["headers"], json=good)
    assert r.status_code == 429 and r.json()["error"]["code"] == "challenge_locked"
    assert (await client.get(W, headers=t["headers"])).json() == []


async def test_signature_over_a_different_message_fails(client):
    t = await signup(client)
    acct = Account.create()
    ch = (await connect(client, t["headers"], "ethereum", acct.address)).json()
    phished = ch["message"].replace("wallet.test", "evil.example")
    r = await client.post(
        f"{W}/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": evm_sign(acct, phished)},
    )
    assert r.status_code == 400


async def test_challenge_is_single_use(client):
    t = await signup(client)
    acct = Account.create()
    ch = (await connect(client, t["headers"], "ethereum", acct.address)).json()
    body = {"challenge_id": ch["challenge_id"], "signature": evm_sign(acct, ch["message"])}
    assert (
        await client.post(f"{W}/verify-ownership", headers=t["headers"], json=body)
    ).status_code == 200
    r = await client.post(f"{W}/verify-ownership", headers=t["headers"], json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "challenge_used"


async def test_expired_challenge(client, db):
    t = await signup(client)
    acct = Account.create()
    ch = (await connect(client, t["headers"], "ethereum", acct.address)).json()
    await db.execute(text("UPDATE wallet_challenges SET expires_at = now() - interval '1 second'"))
    await db.commit()
    r = await client.post(
        f"{W}/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": evm_sign(acct, ch["message"])},
    )
    assert r.status_code == 410 and r.json()["error"]["code"] == "challenge_expired"


async def test_other_users_challenge_is_invisible(client):
    a, b = await signup(client), await signup(client)
    acct = Account.create()
    ch = (await connect(client, a["headers"], "ethereum", acct.address)).json()
    r = await client.post(
        f"{W}/verify-ownership",
        headers=b["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": evm_sign(acct, ch["message"])},
    )
    assert r.status_code == 404


async def test_address_and_network_validation(client):
    t = await signup(client)
    cases = [
        (
            "ethereum",
            "0xdAC17F958D2ee523a2206206994597C13D831Ec7",
            "invalid_address",
        ),  # bad checksum
        (
            "tron",
            "0xdAC17F958D2ee523a2206206994597C13D831ec7",
            "invalid_address",
        ),  # EVM addr on TRON
        ("bsc", Account.create().address, "unsupported_network"),  # disabled until approved
        ("dogecoin", Account.create().address, "unsupported_network"),
    ]
    for network, address, code in cases:
        r = await connect(client, t["headers"], network, address)
        assert r.status_code == 422, (network, r.text)
        assert r.json()["error"]["code"] == code


async def test_register_then_verify_existing_wallet(client):
    t = await signup(client)
    eth, trx = Account.create(), Account.create()
    trx_addr, _ = tron_sign(trx.key, "x")
    r = await client.post(
        W,
        headers=t["headers"],
        json={
            "wallet_type": "created",
            "label": "My wallet",
            "addresses": [
                {"network": "ethereum", "address": eth.address},
                {"network": "tron", "address": trx_addr},
            ],
        },
    )
    assert r.status_code == 201, r.text
    w = r.json()
    assert {a["verification_status"] for a in w["addresses"]} == {"unverified"}

    ch = (await connect(client, t["headers"], "tron", trx_addr, wallet_id=w["id"])).json()
    _, sig = tron_sign(trx.key, ch["message"])
    r = await client.post(
        f"{W}/verify-ownership",
        headers=t["headers"],
        json={"challenge_id": ch["challenge_id"], "signature": sig},
    )
    assert r.status_code == 200
    status = {a["network"]: a["verification_status"] for a in r.json()["addresses"]}
    assert status == {"ethereum": "unverified", "tron": "verified"}
    assert r.json()["id"] == w["id"]

    # A different TRON address can't be attached to the same wallet.
    other_addr, _ = tron_sign(Account.create().key, "x")
    r = await connect(client, t["headers"], "tron", other_addr, wallet_id=w["id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "network_address_mismatch"


async def test_duplicate_address_for_same_user(client):
    t = await signup(client)
    acct = Account.create()
    body = {
        "wallet_type": "connected",
        "addresses": [{"network": "ethereum", "address": acct.address}],
    }
    assert (await client.post(W, headers=t["headers"], json=body)).status_code == 201
    r = await client.post(W, headers=t["headers"], json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "address_already_registered"
    r = await connect(client, t["headers"], "ethereum", acct.address)
    assert r.status_code == 409


async def test_ownership_isolation(client):
    a, b = await signup(client), await signup(client)
    body = {
        "wallet_type": "connected",
        "addresses": [{"network": "ethereum", "address": Account.create().address}],
    }
    wid = (await client.post(W, headers=a["headers"], json=body)).json()["id"]
    assert (await client.get(f"{W}/{wid}", headers=b["headers"])).status_code == 404
    assert (await client.delete(f"{W}/{wid}", headers=b["headers"])).status_code == 404
    assert (await client.get(f"{W}/{wid}", headers=a["headers"])).status_code == 200
    assert (await client.get(W, headers=b["headers"])).json() == []


async def test_disconnect(client):
    t = await signup(client)
    acct = Account.create()
    body = {
        "wallet_type": "connected",
        "addresses": [{"network": "ethereum", "address": acct.address}],
    }
    wid = (await client.post(W, headers=t["headers"], json=body)).json()["id"]
    assert (await client.delete(f"{W}/{wid}", headers=t["headers"])).status_code == 204
    assert (await client.get(W, headers=t["headers"])).json() == []
    all_ = (await client.get(W, headers=t["headers"], params={"include_disconnected": True})).json()
    assert all_[0]["status"] == "disconnected"
    # The address is free to be registered again in a new wallet.
    assert (await client.post(W, headers=t["headers"], json=body)).status_code == 201


async def test_wallet_endpoints_need_auth(client):
    for method, path in [("get", W), ("post", f"{W}/connect"), ("post", f"{W}/verify-ownership")]:
        r = await getattr(client, method)(path)
        assert r.status_code in (401, 422)
        if r.status_code == 422:  # body validation can run first; make sure auth still applies
            r = await getattr(client, method)(path, json={})
        assert r.status_code == 401
