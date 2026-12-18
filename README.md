# Multi-Chain USDT Wallet Backend

Non-custodial backend for a mobile USDT wallet on **Ethereum (ERC-20)**, **TRON (TRC-20)** and,
if approved, **BNB Smart Chain**. Users keep their own keys. The backend registers public
addresses, proves wallet ownership with signed challenges, and (from Phase 2) reads balances and
verifies transactions directly on-chain. It never fabricates balances or treats database rows as
proof of payment.

Stack: Python 3.12, FastAPI, SQLAlchemy 2 (async) + asyncpg, Alembic, PostgreSQL 16, Redis 7.

> **Status: Phase 1 of 7 complete** (foundation, auth, wallet ownership). Chain connectivity,
> balances and transaction verification come next. See [docs/architecture.md](docs/architecture.md).
> Not for real funds until the whole build and an independent security review are complete.

## Run locally

Requirements: Docker, [uv](https://docs.astral.sh/uv/).

```bash
docker compose up -d postgres redis
cp .env.example .env            # then set JWT_SECRET (instructions inside)
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

API docs: http://localhost:8000/docs

Create the first administrator:

```bash
uv run python -m app.cli create-admin admin@example.com
```

Or run everything in containers: `docker compose --profile app up --build`.

## Tests

The suite runs against a real PostgreSQL database (`usdt_test` on the compose Postgres) and
rebuilds the schema through the migrations each run.

```bash
docker compose exec postgres psql -U usdt -c "CREATE DATABASE usdt_test"   # once
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## API (Phase 1)

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/auth/register` | Register |
| POST | `/api/v1/auth/login` | Log in (optional device info) |
| POST | `/api/v1/auth/refresh` | Rotate tokens |
| POST | `/api/v1/auth/logout` | End this session, or all (`{"all_devices": true}`) |
| GET | `/api/v1/users/me` | Current user |
| GET / DELETE | `/api/v1/users/me/sessions[/{id}]` | List / revoke sessions |
| POST | `/api/v1/wallets` | Register public addresses (unverified) |
| POST | `/api/v1/wallets/connect` | Get a one-time message to sign |
| POST | `/api/v1/wallets/verify-ownership` | Submit the signature |
| GET | `/api/v1/wallets`, `/api/v1/wallets/{id}` | List / get wallets |
| DELETE | `/api/v1/wallets/{id}` | Disconnect (soft delete) |
| GET | `/api/v1/networks`, `/api/v1/tokens` | Enabled networks / approved tokens |
| GET | `/api/v1/admin/audit-logs`, `/admin/tokens`, `/admin/networks` | Admin only |
| GET | `/health/live`, `/health/ready` | Liveness / readiness |

Errors always look like `{"error": {"code": "...", "message": "...", "details": ...}}`.

## Security notes

- Never commit `.env` or RPC provider keys. This repository is public.
- No private keys, seed phrases or signing material ever reach this service.
- Token contracts are seeded disabled. The database refuses to enable one until its
  verification source and date are recorded.

## Licence

Not yet chosen (all rights reserved until a licence is added).
