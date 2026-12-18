import time

import jwt
from sqlalchemy import text

from tests.conftest import PASSWORD, signup


async def test_register_login_me(client):
    t = await signup(client, "Alice@Example.com")
    r = await client.get("/api/v1/users/me", headers=t["headers"])
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == "alice@example.com"  # normalised
    assert body["role"] == "user"
    assert "password_hash" not in body


async def test_duplicate_email(client):
    await signup(client, "bob@example.com")
    r = await client.post(
        "/api/v1/auth/register", json={"email": "BOB@example.com", "password": PASSWORD}
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "email_taken"


async def test_weak_password_rejected(client):
    for pw in ["short1", "aaaaaaaaaaaa", "123456789012"]:
        r = await client.post(
            "/api/v1/auth/register", json={"email": "c@example.com", "password": pw}
        )
        assert r.status_code == 422, pw
        assert r.json()["error"]["code"] == "validation_error"


async def test_wrong_password_is_audited_without_secrets(client, db):
    t = await signup(client, "dave@example.com")
    r = await client.post(
        "/api/v1/auth/login", json={"email": "dave@example.com", "password": "nope-nope-1"}
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_credentials"
    r = await client.post(
        "/api/v1/auth/login", json={"email": "ghost@example.com", "password": "nope-nope-1"}
    )
    assert r.status_code == 401  # same answer for unknown accounts

    rows = (
        await db.execute(text("SELECT action, details::text FROM audit_logs ORDER BY created_at"))
    ).all()
    actions = [a for a, _ in rows]
    assert actions.count("auth.login.failure") == 2
    dump = " ".join(d for _, d in rows)
    assert "nope-nope-1" not in dump and t["refresh_token"] not in dump and "ghost@" not in dump


async def test_refresh_rotates_and_reuse_kills_session(client):
    t = await signup(client)
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": t["refresh_token"]})
    assert r.status_code == 200
    t2 = r.json()
    assert t2["refresh_token"] != t["refresh_token"]
    assert t2["session_id"] == t["session_id"]

    # Replaying the old token = theft signal: the whole session is revoked.
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": t["refresh_token"]})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "refresh_token_reused"
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": t2["refresh_token"]})
    assert r.json()["error"]["code"] == "session_revoked"
    r = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {t2['access_token']}"}
    )
    assert r.status_code == 401


async def test_garbage_refresh_token(client):
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": "x" * 60})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_refresh_token"


async def test_logout_revokes_access_token_immediately(client):
    t = await signup(client)
    assert (await client.post("/api/v1/auth/logout", headers=t["headers"])).status_code == 204
    r = await client.get("/api/v1/users/me", headers=t["headers"])
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "session_revoked"


async def test_logout_all_devices(client):
    t = await signup(client, "eve@example.com")
    r = await client.post(
        "/api/v1/auth/login", json={"email": "eve@example.com", "password": PASSWORD}
    )
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = await client.post("/api/v1/auth/logout", headers=t["headers"], json={"all_devices": True})
    assert r.status_code == 204
    assert (await client.get("/api/v1/users/me", headers=other)).status_code == 401


async def test_session_list_and_revoke(client):
    t = await signup(client, "fay@example.com")
    r = await client.post(
        "/api/v1/auth/login",
        json={
            "email": "fay@example.com",
            "password": PASSWORD,
            "device": {"device_id": "iphone-abc-123", "platform": "ios"},
        },
    )
    phone = r.json()
    sessions = (await client.get("/api/v1/users/me/sessions", headers=t["headers"])).json()
    assert len(sessions) == 2
    assert sum(s["current"] for s in sessions) == 1
    r = await client.delete(
        f"/api/v1/users/me/sessions/{phone['session_id']}", headers=t["headers"]
    )
    assert r.status_code == 204
    r = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {phone['access_token']}"}
    )
    assert r.status_code == 401


async def test_cannot_revoke_someone_elses_session(client):
    a = await signup(client)
    b = await signup(client)
    r = await client.delete(f"/api/v1/users/me/sessions/{b['session_id']}", headers=a["headers"])
    assert r.status_code == 404
    assert (await client.get("/api/v1/users/me", headers=b["headers"])).status_code == 200


async def test_login_rate_limited(client):
    await signup(client, "gil@example.com")
    codes = []
    for _ in range(12):
        r = await client.post(
            "/api/v1/auth/login", json={"email": "gil@example.com", "password": "wrong-pass-1"}
        )
        codes.append(r.status_code)
    assert 429 in codes
    r429 = await client.post(
        "/api/v1/auth/login", json={"email": "gil@example.com", "password": PASSWORD}
    )
    assert r429.status_code == 429 and "Retry-After" in r429.headers


async def test_forged_and_expired_tokens_rejected(client):
    t = await signup(client)
    claims = jwt.decode(t["access_token"], options={"verify_signature": False})
    forged = jwt.encode(
        {**claims, "role": "admin"}, "wrong-secret-wrong-secret-wrong-secret", algorithm="HS256"
    )
    none_alg = jwt.encode(claims, key=None, algorithm="none")
    expired = jwt.encode(
        {**claims, "exp": int(time.time()) - 10},
        "test-secret-not-for-production-0123456789abcdef",
        algorithm="HS256",
    )
    for tok in [forged, none_alg, expired, "not-a-jwt"]:
        r = await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 401, tok
    assert (await client.get("/api/v1/users/me")).status_code == 401


async def test_disabled_account(client, db):
    t = await signup(client, "hal@example.com")
    await db.execute(text("UPDATE users SET status = 'disabled' WHERE email = 'hal@example.com'"))
    await db.commit()
    assert (await client.get("/api/v1/users/me", headers=t["headers"])).status_code == 401
    r = await client.post(
        "/api/v1/auth/login", json={"email": "hal@example.com", "password": PASSWORD}
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "account_disabled"
