# Operations runbook

For whoever deploys and runs the backend. Architecture: [architecture.md](architecture.md).
Mobile side: [mobile-integration.md](mobile-integration.md).

## 1. What runs

| Process | Command | Instances | Purpose |
|---|---|---|---|
| API | `uvicorn app.main:app` | 2+ behind a load balancer | REST API |
| listener | `python -m app.workers.listener` | 1+ (extra ones wait; a row lock keeps one active per network) | Scans each network for approved-token transfers to verified addresses; reorg rollback |
| verification | `python -m app.workers.verification` | 1+ (row locks prevent double work) | Moves submitted hashes PENDING → CONFIRMED → FINALIZED / FAILED / DROPPED; expires intents |
| reconciliation | `python -m app.workers.reconciliation` | 1 (advisory lock) | Compares final on-chain balances with indexed events; replays gaps; records findings |
| monitor | `python -m app.workers.monitor` | 1 | Evaluates alert rules every minute; optional webhook |

Every worker also takes `--once` for a single pass (useful in cron-style platforms and for debugging).

Dependencies: PostgreSQL 16 (the tested version), Redis 7 (rate limits shared across API instances).

`docker compose --profile app up --build` runs everything locally.

## 2. Configuration

All settings come from environment variables (see `.env.example`). Production essentials:

| Variable | Production value |
|---|---|
| `ENVIRONMENT` | `production` (disables `/docs`, enables HSTS) |
| `DATABASE_URL` | Managed Postgres, TLS, encrypted at rest, least-privilege role |
| `REDIS_URL` | Required when more than one API instance runs |
| `JWT_SECRET` | 48+ random bytes from a secret manager |
| `APP_DOMAIN`, `APP_URI` | The real domain; it is bound into every ownership message users sign |
| `RPC_URLS` | Paid primary + independent backup per network (JSON). **Never** in the app or the repo |
| `TRONGRID_API_KEY` | Required for mainnet TRON (block scans are rate-limited without it) |
| `TRUST_PROXY_HEADERS` | `true` only behind your own proxy (client IPs for rate limits and audit) |
| `CORS_ORIGINS` | Only if a web client exists |
| `ALERT_WEBHOOK_URL`, `METRICS_TOKEN` | Ops alerting and Prometheus |

Secrets (`JWT_SECRET`, `RPC_URLS` with keys, `TRONGRID_API_KEY`, `ALERT_WEBHOOK_URL`,
`METRICS_TOKEN`, DB password) live in the platform's secret manager. The repository is public.

## 3. Deploy

1. Build: `docker build -t usdt-backend:<version> .` and scan the image (`trivy image …`).
2. Migrate (one-off job, before new code serves traffic): `alembic upgrade head`.
   Migrations are forward-compatible with the previous release; `alembic downgrade -1` exists
   for every revision but is a last resort on production data.
3. Roll the API, then the workers. Workers stop cleanly on SIGTERM (finish the current pass).
4. Check: `GET /health/ready` (DB), `GET /api/v1/admin/status` (all networks `ok`, every worker
   heartbeat < 2 min, no critical alerts).

First deployment only: `python -m app.cli create-admin you@example.com` (prompts for a password).

## 4. Enabling a token (the only way a token becomes visible)

Tokens are seeded **disabled and unverified**. The database refuses `enabled = true` until a
verification is recorded.

1. Check the contract address against **Tether's published list** and two independent explorers
   (Etherscan / Tronscan). For BSC-USD: it is Binance-Peg, not Tether-issued; it needs the
   client's explicit approval and must stay labelled `bridged_pegged`.
2. `POST /api/v1/admin/tokens/{id}/verify` with `verification_source` (the URLs you checked) and
   `expected_decimals`. The backend re-reads `decimals()` on chain and refuses a mismatch.
3. Mainnet only: confirm the acceptance report passes on the testnets and the external security
   review is signed off.
4. `POST /api/v1/admin/tokens/{id}/enable`.
5. Every step is in `GET /api/v1/admin/audit-logs`.

Disable instantly with `POST /api/v1/admin/tokens/{id}/disable`. Balances and new transfers
stop being served for it; existing records stay.

## 5. Alerts: what to do

`GET /api/v1/admin/alerts` lists open alerts; each has `code`, `subject`, `severity`, `details`.
An alert resolves itself when its condition clears and stays in history.

| Alert | Severity | Likely cause | Action |
|---|---|---|---|
| `network_down` | critical | Every RPC provider for a network failing | Check provider status pages and keys. Balances return 503 (never zero); verification is deferred, not failed. Add or replace a provider in `RPC_URLS` and restart. |
| `network_degraded` / `provider_lagging` | warning | One provider down or behind | Usually transient. If it persists, rotate the provider. |
| `provider_disabled` | critical | An endpoint serves a **different chain id** | Misconfiguration or a hijacked endpoint. Remove it from `RPC_URLS` immediately; investigate. |
| `indexer_not_running` | warning | No listener heartbeat for a network | Start the listener; check its logs. |
| `indexer_stalled` | critical | Listener heartbeat stale | Process hung or crashed. Restart; check DB connectivity and logs for the last error (`/admin/indexers`). |
| `indexer_lagging` | warning | Cursor far behind head | Provider rate limits (TRON without an API key) or a backlog after downtime. It catches up in chunks; raise `TRON_BLOCKS_PER_PASS` / provider tier if it doesn't. |
| `indexer_errors` | warning | Passes failing repeatedly | `GET /admin/indexers` shows `last_error`. |
| `worker_not_running` / `worker_stalled` | warning / critical | Verification or reconciliation worker down | Restart it. Users still see their submitted hashes as PENDING meanwhile; nothing is lost. |
| `verification_backlog` | warning | PENDING transactions older than 30 min | Providers down, worker down, or a congested chain. Check the other alerts first. |
| `reconciliation_findings` | warning | On-chain balance change not explained by indexed events | §6. |
| `finality_violation` | **critical** | The chain reorganised **below** what was treated as final | §7. |
| `reorg_detected` | info | A normal shallow reorg was rolled back and re-scanned | None; it is logged for audit. Frequent deep reorgs: check providers. |
| `login_failures_account` / `login_failures_ip` | warning | Password guessing | Rate limits already apply. Consider blocking the IP at the edge; contact the user if one account is targeted. |
| `refresh_token_reuse` | warning | A rotated refresh token was replayed (possible token theft) | The session was already ended. Check the user's security events; contact them if repeated. |
| `ownership_failures` | warning | Many bad wallet signatures | Someone probing addresses. Challenges already lock after 5 attempts. |
| `dropped_submissions` | warning | Many hashes that never mined | Client bug or spam. Check which users (audit log `transaction.submitted`). |

## 6. Reconciliation findings

`GET /api/v1/admin/reconciliation/findings?status=open`. A finding means the final on-chain
balance of a watched address moved by an amount the indexed events don't explain.

1. The worker has already replayed the block range once. If the finding is still open, compare
   the address on an explorer with `GET /transactions?wallet_id=…` for the owner.
2. A missed range (provider returned incomplete logs): `POST /api/v1/admin/indexers/{network}/replay`
   with `from_block`/`to_block`. Replay is idempotent.
3. A non-standard token behaviour (e.g. a blacklist burn, which emits no Transfer) explains a
   difference without a transfer. Resolve with a note:
   `POST /api/v1/admin/reconciliation/findings/{id}/resolve`.

## 7. Finality violation (critical incident)

Final transactions are never rewritten automatically. The listener records an
`indexer.finality_violation` audit entry and continues with the canonical chain.

1. Freeze: disable the affected token(s) (§4) so no new balances or transfers are served.
2. Confirm on two explorers which block is canonical; collect the affected transaction ids from
   the audit entry.
3. Check the providers: a single misbehaving provider can fake a reorg. Remove it.
4. Decide with the client how to communicate to affected users. Correct records only through a
   reviewed, audited admin change (there is deliberately no endpoint for it).

## 8. Suspected backend compromise

The backend holds no keys, so attackers cannot move user funds through it. What they could try
is to show wrong data or serve a malicious unsigned transaction. The mobile app's pre-sign check
(`checkPrepared`, pinned token list) refuses those.

1. Rotate `JWT_SECRET` (logs every user out), DB credentials, RPC keys, webhook and metrics tokens.
2. Review `admin/audit-logs` for token enable/verify changes and admin creation.
3. Diff the token registry against Tether's published list.
4. Rebuild from a clean image; redeploy.

## 9. Routine tasks

| Task | How |
|---|---|
| Backups | Managed Postgres point-in-time recovery; test a restore quarterly. Redis holds only rate-limit counters (no backup needed). |
| Restore | Restore DB, run `alembic upgrade head`, start workers: listeners resume from their persisted cursors, and reconciliation catches anything in between. |
| Add an RPC provider | Append to `RPC_URLS` for the network; restart API and workers. A wrong chain id disables it automatically. |
| Rotate `JWT_SECRET` | Set the new value and restart. All sessions end; users sign in again. |
| Make or remove an admin | `python -m app.cli create-admin`; demote with SQL (audited separately by DB logs). |
| Re-run acceptance | `uv run python scripts/acceptance_report.py` (testnets) before every release that touches chain code. |
| Dependency scan | `uvx pip-audit -r <(uv export --no-dev --no-hashes)`, `npm audit` in `clients/typescript`, `trivy image` on the built image. |
| Metrics | `GET /metrics` with `Authorization: Bearer $METRICS_TOKEN` (Prometheus text format). |
| Support request | Ask the user for the `X-Request-ID` the app shows; grep the access log for `rid=<id>`. |

## 10. Mainnet go-live checklist

- [ ] External security review completed and findings closed
- [ ] Acceptance report: all criteria pass on Sepolia and Nile, including the funded outgoing-transfer test
- [ ] Paid RPC providers (primary + backup per network), TronGrid API key
- [ ] Mainnet token entries verified against Tether's list (§4) and enabled by a second admin
- [ ] BSC: client approval recorded, or left disabled
- [ ] `ENVIRONMENT=production`, real `APP_DOMAIN`/`APP_URI`, TLS, `TRUST_PROXY_HEADERS` correct
- [ ] Secrets in a secret manager; none in images, repo or app
- [ ] Alert webhook tested; Prometheus scraping; on-call owner named
- [ ] DB backups and a tested restore
- [ ] Dependency and container scans clean or risk-accepted
- [ ] Mobile app release passes its checklist (mobile-integration.md §10)
