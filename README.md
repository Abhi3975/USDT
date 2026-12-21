# Multi-Chain USDT Wallet Backend

Non-custodial backend for a mobile USDT wallet on **Ethereum (ERC-20)**, **TRON (TRC-20)** and,
if approved, **BNB Smart Chain**. Users keep their own keys. The backend registers public
addresses, proves wallet ownership with signed challenges, and (from Phase 2) reads balances and
verifies transactions directly on-chain. It never fabricates balances or treats database rows as
proof of payment.

Stack: Python 3.12, FastAPI, SQLAlchemy 2 (async) + asyncpg, Alembic, PostgreSQL 16, Redis 7.

> **Status: all 7 phases built.** Foundation, auth, wallet ownership, chain adapters, on-chain
> balances, the token registry workflow, the verification engine, listeners with reorg rollback
> and reconciliation, history, health and monitoring, the mobile integration guide with a tested
> reference client, the live testnet acceptance suite, the runbook and the security review
> brief. Mainnet stays off until the external security review (see the go-live checklist in
> [docs/runbook.md](docs/runbook.md)).
>
> **Acceptance (spec §11):** [docs/acceptance-report.md](docs/acceptance-report.md) ·
> **Operations:** [docs/runbook.md](docs/runbook.md) ·
> **Security review:** [docs/security-review.md](docs/security-review.md)
>
> **Web dashboard:** [clients/web](clients/web): sign in, connect MetaMask / TronLink, real
> on-chain balances, history and wallet-signed transfers.
> Try it by hand with real testnet wallets: [docs/try-it.md](docs/try-it.md).
>
> **Mobile developers:** start with [docs/mobile-integration.md](docs/mobile-integration.md)
> and [clients/typescript](clients/typescript). OpenAPI: [docs/openapi.json](docs/openapi.json).
> See [docs/architecture.md](docs/architecture.md).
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

Background workers (each also takes `--once` for a single pass):

```bash
uv run python -m app.workers.listener              # chain listeners, all enabled networks
uv run python -m app.workers.verification          # re-checks unsettled transactions
uv run python -m app.workers.reconciliation        # balances vs indexed events
uv run python -m app.workers.monitor               # alert rules, every minute
```

Or run everything in containers: `docker compose --profile app up --build` (API + 4 workers).
Any worker can run as several copies: listeners lock their network's cursor, verification
claims rows with `SKIP LOCKED`, and reconciliation takes a PostgreSQL advisory lock.

## Tests

The suite runs against a real PostgreSQL database (`usdt_test` on the compose Postgres) and
rebuilds the schema through the migrations each run.

```bash
docker compose exec postgres psql -U usdt -c "CREATE DATABASE usdt_test"   # once
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

Live checks against the real Sepolia and Nile testnets: balances read through the API are
re-checked at the same block against a different RPC provider, and recent real USDT transfers
are run through the verification engine and compared with the chain's own logs:

```bash
RUN_LIVE=1 uv run pytest tests/test_live_testnets.py -s
```

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/auth/register` | Register |
| POST | `/api/v1/auth/login` | Log in (optional device info) |
| POST | `/api/v1/auth/refresh` | Rotate tokens |
| POST | `/api/v1/auth/logout` | End this session, or all (`{"all_devices": true}`) |
| GET | `/api/v1/users/me` | Current user |
| GET / DELETE | `/api/v1/users/me/sessions[/{id}]` | List / revoke sessions |
| GET | `/api/v1/users/me/security-events` | Login history and security events (`?action=auth.login`) |
| GET | `/api/v1/notifications` | Transaction status notifications (`?unread_only=true`) |
| POST | `/api/v1/notifications/{id}/read`, `/notifications/read-all` | Mark read |
| POST | `/api/v1/wallets` | Register public addresses (unverified) |
| POST | `/api/v1/wallets/connect` | Get a one-time message to sign |
| POST | `/api/v1/wallets/verify-ownership` | Submit the signature |
| GET | `/api/v1/wallets`, `/api/v1/wallets/{id}` | List / get wallets |
| DELETE | `/api/v1/wallets/{id}` | Disconnect (soft delete) |
| GET | `/api/v1/networks`, `/api/v1/tokens` | Enabled networks / approved tokens |
| GET | `/api/v1/balances/{network}/{address}` | On-chain balances of any address (`?token=`, `?commitment=latest\|final`, `?refresh=true`) |
| GET | `/api/v1/wallets/{id}/balances` | On-chain balances of every address in your wallet |
| POST | `/api/v1/transactions/prepare` | Validate a send (address, decimals, on-chain balance, fee) and get the unsigned call for the wallet to sign |
| POST | `/api/v1/transactions/submit` | Record the hash the wallet broadcast; details are then read from the chain |
| POST | `/api/v1/transactions/verify` | Re-check a recorded transaction now |
| GET | `/api/v1/transactions` | Your history: `?network= &status=PENDING,CONFIRMED &direction=incoming\|outgoing\|self &token= &wallet_id= &since= &until=`, `?cursor=` paging |
| GET | `/api/v1/transactions/export` | The same history as CSV (up to 5000 rows) |
| GET | `/api/v1/transactions/{id}` | One transaction with its events and status history |
| GET | `/api/v1/transactions/hash/{hash}?network=` | Your record, or a live read-only chain lookup |
| GET | `/api/v1/blockchain/health` | RPC providers and listener (indexer) status per network |
| GET | `/api/v1/admin/audit-logs`, `/admin/tokens`, `/admin/networks` | Admin only |
| POST | `/api/v1/admin/tokens`, `/admin/tokens/{id}/verify\|enable\|disable` | Registry workflow (admin) |
| GET | `/api/v1/admin/indexers` | Listener cursors (admin) |
| POST | `/api/v1/admin/indexers/{network}/replay` | Re-scan a block range, optionally for one address (admin) |
| GET / POST | `/api/v1/admin/reconciliation/findings[/{id}/resolve]` | Unexplained balance changes (admin) |
| GET | `/api/v1/admin/status` | Overview: networks, listeners, workers, backlog, open alerts (admin) |
| GET / POST | `/api/v1/admin/alerts`, `/admin/alerts/evaluate` | Monitoring alerts (admin) |
| GET | `/metrics` | Prometheus metrics; off unless `METRICS_TOKEN` is set (bearer token) |
| GET | `/api/v1/admin/blockchain-status` | Per-provider latency, lag, chain-id check (admin) |
| GET | `/health/live`, `/health/ready` | Liveness / readiness |

Every response carries `X-Request-ID` (a client-supplied one is kept when well formed).
Errors always look like `{"error": {"code": "...", "message": "...", "details": ...}}`.

## Sending USDT (non-custodial flow)

1. App calls `POST /transactions/prepare` (send an `Idempotency-Key` header so retries are
   safe). The backend checks the recipient, the amount's decimal
   places, the on-chain token balance and the network fee, and returns an **unsigned** contract
   call plus an `intent_id`.
2. The user reviews and signs it **in their own wallet**, which broadcasts it.
3. App calls `POST /transactions/submit` with the hash and the `intent_id`.
4. The backend reads the receipt and Transfer events from the chain. The transfer must match the
   prepared intent exactly (token, sender, recipient, amount). Status then moves
   `PENDING -> CONFIRMED -> FINALIZED` as the network's finality policy is met, or to
   `FAILED` / `DROPPED` / `REPLACED`. Every change is kept in the status history.

A hash, screenshot or client callback is never proof of payment; only the chain is.
Incoming transfers need no app call at all: the listeners find them for every proven address.

## Making a token live (registry workflow)

1. `POST /api/v1/admin/tokens`: network, contract, classification, issuer. The server reads
   symbol, name and decimals from the contract and stores the entry **disabled**.
2. Check the address against the issuer's official documentation and a trusted explorer.
3. `POST /api/v1/admin/tokens/{id}/verify` with where you checked and the issuer's stated
   decimals. The contract is re-read; registry, chain and issuer decimals must all agree.
4. `POST /api/v1/admin/tokens/{id}/enable`. Every step is in the audit log.

The two testnet test tokens (Sepolia and Nile) and the mainnet USDT entries are seeded disabled
and go through the same steps.

## Security notes

- Never commit `.env` or RPC provider keys. This repository is public.
- No private keys, seed phrases or signing material ever reach this service.
- Token contracts are seeded disabled. The database refuses to enable one until its
  verification source and date are recorded.

## Licence

Not yet chosen (all rights reserved until a licence is added).
