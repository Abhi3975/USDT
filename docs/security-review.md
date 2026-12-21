# Security review brief

The spec (§10, §13) requires an independent security assessment before real-money launch. This
page gives the reviewer the scope, the threat model and where each control lives.

## Scope

| Component | Location |
|---|---|
| REST API (FastAPI) | `app/api`, `app/services`, `app/core` |
| Chain adapters and RPC failover | `app/chains` |
| Workers (listener, verification, reconciliation, monitor) | `app/workers` |
| Database schema and constraints | `migrations/versions` |
| Mobile reference client (pre-sign checks, WDK wallet) | `clients/typescript/src` |
| Deployment | `Dockerfile`, `docker-compose.yml`, `docs/runbook.md` |

Out of scope: the production mobile app itself (not built here), wallet libraries (Tether WDK,
WalletConnect, TronLink) and the RPC providers.

## What the system must never do

1. Hold, receive or derive user private keys or recovery phrases, or sign for users.
2. Report a balance that was not read from an approved contract on chain.
3. Report a transfer as confirmed or final when the chain does not show it, or show it as successful when it reverted.
4. Serve a token that was not verified and enabled by an admin, or present a pegged token as Tether-issued.
5. Let one user read or change another user's records.

## Threats and controls

| Threat | Control | Where |
|---|---|---|
| Backend compromise used to steal funds | No key material anywhere; no signing code; the app decodes the prepared call and refuses mismatches against a pinned token list | `clients/typescript/src/checks.ts`, `pinned.ts` |
| Fake balance / fake success | Balances read at a stated block; statuses derived only from receipts and Transfer logs of allowlisted contracts; canonical-block hash check; finality by `finalized` tag / TRON solidified blocks | `app/services/balance_service.py`, `verification_service.py`, `app/chains/evm.py`, `tron.py` |
| Malicious or wrong RPC provider | Chain id checked on first use (mismatch disables the endpoint); multiple providers; balance reads bracketed by block hash; reconciliation against final balances | `app/chains/rpc.py`, `reconciliation_service.py` |
| Counterfeit token | Admin verify step re-reads decimals on chain; DB constraint refuses enabling unverified tokens; classification (`tether_issued` / `bridged_pegged` / `test_token`) on every response | `registry_service.py`, migration `0001` |
| Address spoofing (claiming someone else's address) | One-time, expiring, domain- and network-bound challenges; EIP-191 / TIP-191 signature recovery; attempt lockout; only VERIFIED addresses count anywhere | `wallet_service.py`, `app/chains/signatures.py` |
| Account takeover | Argon2 password hashing, short-lived JWTs, rotating refresh tokens with reuse detection (ends the session), per-device sessions, rate limits, audited logins | `auth_service.py`, `app/core/security.py`, `rate_limit.py` |
| Duplicate / replayed processing | Unique constraints on hashes and (tx, log index); idempotency keys on prepare; row locks in workers | migrations `0003`, `0004` |
| Reorgs | Stored block hashes, ancestor search, rollback and re-scan; final rows never rewritten (finality violations are alerted) | `indexer_service.py` |
| Data leakage between users | Every query scoped by owner or by verified-address involvement; ids are UUIDs; 404 for others' records | `transaction_service._visible_clause`, `history_service.py` |
| Secrets in logs | Access log has path and status only; audit details whitelisted; emails stored as hashes in audit | `app/main.py`, `app/services/audit.py` |
| CSV export injection | Cells starting with `= + - @` are prefixed | `history_service._cell` |
| Tampering with history | Append-only triggers on `audit_logs` and `transaction_status_history` | migration `0001` |

## Evidence available to the reviewer

- 177 automated tests (`uv run pytest`), including the deterministic reorg, outage and idempotency cases.
- Live acceptance report on Sepolia and Nile: `docs/acceptance-report.md` (regenerate with `scripts/acceptance_report.py`).
- Client tests including tampered-server responses: `cd clients/typescript && npm test`.
- OpenAPI: `docs/openapi.json`.

## Known limits and open items

- Ownership is proven per address, not per device: anyone holding the key can register the address.
- Public RPC endpoints are used by default; production requires paid providers (runbook §2).
- Rate limiting is per process unless `REDIS_URL` is set.
- Push notification delivery (FCM/APNs) is not implemented yet.
- The outgoing-transfer acceptance test needs funded test wallets (see the acceptance report).
- Dependency and container scans are documented (runbook §9) but must be run by the release pipeline and reviewed.
