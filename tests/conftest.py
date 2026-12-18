"""Tests run against a real PostgreSQL database (docker compose up -d postgres).

TEST_DATABASE_URL defaults to the usdt_test database on the compose Postgres. Every test session
rebuilds the schema through Alembic, so the migrations themselves are tested too.
"""

import os
import subprocess
import sys
import uuid

TEST_DB = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://usdt:usdt@localhost:5433/usdt_test"
)
os.environ.update(
    DATABASE_URL=TEST_DB,
    ENVIRONMENT="test",
    JWT_SECRET="test-secret-not-for-production-0123456789abcdef",
    APP_DOMAIN="wallet.test",
    APP_URI="https://wallet.test",
    REDIS_URL="",
)

import pytest  # noqa: E402
from eth_account import Account  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.rate_limit import get_rate_limiter  # noqa: E402
from app.db.session import dispose_engine, get_sessionmaker  # noqa: E402

get_settings.cache_clear()

# Tables wiped between tests. Seeded networks and tokens are kept: no CASCADE, because
# token_registry references users (verified_by) and must survive. Users are then DELETEd, which
# sets token_registry.verified_by to NULL.
_TRUNCATE = (
    "TRUNCATE audit_logs, notifications, transaction_status_history, transaction_events, "
    "transactions, indexer_blocks, balance_snapshots, reconciliation_findings, worker_heartbeats, system_alerts, "
    "wallet_challenges, wallet_addresses, wallets, user_sessions, device_sessions, "
    "indexer_cursors"
)


def _alembic(*args: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        check=True,
        env=os.environ.copy(),
        capture_output=True,
    )


@pytest.fixture(scope="session", autouse=True)
async def database():
    # Clear rows a crashed earlier run may have left, so the downgrade can't trip over them.
    async with get_sessionmaker()() as db:
        wanted = [t.strip() for t in _TRUNCATE.removeprefix("TRUNCATE").split(",")]
        present = [
            t
            for t in wanted
            if await db.scalar(text(f"SELECT to_regclass('public.{t}') IS NOT NULL"))
        ]
        if present:
            await db.execute(text("TRUNCATE " + ", ".join(present)))
            await db.commit()
    await dispose_engine()
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")
    yield
    await dispose_engine()


@pytest.fixture(autouse=True)
async def clean_state():
    async with get_sessionmaker()() as db:
        await db.execute(text(_TRUNCATE))
        await db.execute(text("DELETE FROM users"))
        await db.execute(
            text(
                "UPDATE token_registry SET enabled = false, verified_at = NULL, verification_source = NULL"
            )
        )
        await db.commit()
    await get_rate_limiter().reset()
    yield


@pytest.fixture
async def db():
    async with get_sessionmaker()() as session:
        yield session


@pytest.fixture
async def client():
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://wallet.test") as c:
        yield c


PASSWORD = "correct-horse-42"


async def signup(client: AsyncClient, email: str | None = None, password: str = PASSWORD) -> dict:
    """Register + log in. Returns the token pair plus ready-made auth headers."""
    email = email or f"user-{uuid.uuid4().hex[:8]}@example.com"
    r = await client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    r = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    tokens = r.json()
    tokens["headers"] = {"Authorization": f"Bearer {tokens['access_token']}"}
    tokens["email"] = email
    tokens["user_id"] = r.json().get("user_id")
    return tokens


async def make_admin(db, email: str) -> None:
    await db.execute(text("UPDATE users SET role = 'admin' WHERE email = :e"), {"e": email})
    await db.commit()


@pytest.fixture
def evm_account():
    return Account.create()


@pytest.fixture
async def chain():
    """Route every network to an in-memory fake chain for the duration of a test."""
    from app.chains.registry import override_adapter_factory
    from app.core.cache import get_cache
    from tests.fake_chain import FakeChain

    fake = FakeChain()
    override_adapter_factory(fake.adapter)
    await get_cache().clear()
    yield fake
    override_adapter_factory(None)
    await get_cache().clear()


async def enable_token(db, contract: str) -> None:
    await db.execute(
        text(
            "UPDATE token_registry SET verified_at = now(), verification_source = 'test fixture', "
            "enabled = true WHERE contract_address = :c"
        ),
        {"c": contract},
    )
    await db.commit()
