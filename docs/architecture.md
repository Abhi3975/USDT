# Architecture

## Principle

The backend is **non-custodial**. It stores public addresses and application records only. It
never receives, stores or derives private keys or recovery phrases, and it never signs a
transaction for a user. The blockchain is the source of truth for balances and transfers; the
database is an indexed view of it.

```
 Mobile app (keys stay on the device: WDK / Trust Wallet Core / WalletConnect / TronLink)
     |  HTTPS, versioned REST (/api/v1), JWT access token
     v
 FastAPI ──> PostgreSQL (users, sessions, wallets, registry, transactions, audit)
     |   └─> Redis (rate limits; job coordination from Phase 4)
     v
 Chain adapters (Phase 2): Ethereum · TRON · BNB Smart Chain (if approved)
     ^
 Workers: listener (per network) · verification_worker · reconciliation_worker · monitor
```

## Wallet ownership proof

1. `POST /api/v1/wallets/connect` with network + address. The server returns a one-time message
   containing its domain, URI, network, address, a random nonce, the challenge id and an expiry
   (5 minutes by default). The message states that signing it cannot move funds.
2. The wallet signs that exact text:
   - EVM: EIP-191 `personal_sign` (MetaMask, WalletConnect, Trust Wallet, ethers `signMessage`).
   - TRON: TronWeb `signMessageV2` (TronLink, WalletConnect-TRON).
3. `POST /api/v1/wallets/verify-ownership` with the challenge id and signature. The server
   recovers the signer and requires it to equal the address. Challenges are single-use, expire,
   belong to one user, and lock after 5 failed attempts.

Compatibility is pinned by tests using signatures produced by TronWeb 6.5.1 and ethers 6.17.

## Authentication

- Passwords: Argon2id.
- Access token: JWT (HS256, 15 min) with issuer, audience, session id. Every request also checks
  the session row, so logout and revocation take effect immediately.
- Refresh token: opaque `<session_id>.<secret>`, only its SHA-256 stored. Rotated on every use.
  Presenting an already-rotated token revokes the whole session (theft detection).
- Rate limits on register / login (per IP and per email) / refresh / challenge creation.
- Audit log for logins (success and failure), refresh reuse, session revocation, wallet
  registration, ownership checks and disconnects. Audit rows never contain passwords, tokens or
  signatures.

## Database rules enforced by PostgreSQL itself

| Rule | How |
|---|---|
| Token amounts never floating point | `NUMERIC(78,0)` base units (fits uint256) |
| A token can't be enabled until verified | CHECK `enabled_requires_verification` on `token_registry` |
| One record per on-chain event | UNIQUE (network, tx hash, log index) on `transaction_events` |
| One record per transaction | UNIQUE (network, tx hash) on `transactions` |
| Audit and status history can't be rewritten | triggers reject UPDATE / DELETE |
| No key material | no column exists that could hold it |

## Chain adapters (Phase 2)

`app/chains/` talks to the chains directly over HTTP. No explorer APIs and no hosted indexers.

- **Provider pool** (`rpc.py`): endpoints are tried in order. Timeouts, HTTP errors, 429s and
  non-JSON answers fail over to the next endpoint and put the failed one in an exponential
  cooldown (max 60 s). A reverted call is a real answer from the chain and is not retried
  elsewhere. Only hostnames are logged or returned, since URLs may contain provider keys.
  Pattern adapted from Bitcart's `MultipleProviderRPC` (MIT), rewritten without web3.py.
- **EVM** (`evm.py`): checks `eth_chainId` on first use of every endpoint; an endpoint on the
  wrong chain is disabled and never used for data. Every `eth_call` is pinned to an explicit
  block number, so the reported block is exactly the state the balance came from. `final` uses
  the `finalized` tag, falling back to head − confirmations where the tag is unsupported.
- **TRON** (`tron.py`): java-tron HTTP API. `final` reads solidified state (`/walletsolidity`).
  TRON's constant-call API doesn't say which block it executed against (its `ref_block` is only
  the transaction reference block, which trails the head; checked against live Nile), so each
  read is bracketed by the head block before and after, and accepted only if both are the same.
- **Balances** (`services/balance_service.py`): only enabled registry tokens are read; any other
  contract is rejected. Decimals are read from the contract at the same block and must equal the
  registry, or the balance is withheld (`token_misconfigured`). If every provider fails the
  answer is 503, never a cached-forever or made-up number. A 10-second cache is optional;
  `refresh=true` bypasses it.

Verified live: the API's balance equals an independent `balanceOf` at the same block from a
different provider (Sepolia latest + finalized, Nile solidified): `tests/test_live_testnets.py`.

Known limits: Nile has a single public provider (TronGrid). The defaults are free public
endpoints; production needs paid endpoints via `RPC_URLS`. TRON endpoints are trusted by
configuration (TRON has no chain id to check).

## Transaction verification (Phase 3)

`app/services/verification_service.py` re-derives a transaction's status from the chain every
time. Nothing the client sends (sender, recipient, amount, token) is used as fact.

Per check (spec §5):

| Check | EVM | TRON |
|---|---|---|
| Right network | `eth_chainId` per endpoint | network-specific endpoints |
| Hash exists | `eth_getTransactionByHash` / `eth_getTransactionReceipt` | `/wallet/gettransactionbyid` / `gettransactioninfobyid` |
| Execution succeeded | receipt `status == 0x1` | `receipt.result == SUCCESS` (REVERT, OUT_OF_ENERGY... fail) |
| Approved token | log address in the enabled registry | log address (41-prefixed) in the enabled registry |
| Transfer decoded | topic `0xddf252ad…`, exactly 3 topics (ERC-721 skipped), `removed` logs skipped | same topic in `log[]`; index = position |
| Sender / recipient / amount | from the decoded event; must match the prepared intent, or involve the submitting wallet | same |
| Block recorded | number + hash; the block at that height must still have that hash | number + `blockID` |
| Finality | `finalized` tag ≥ block (fallback: confirmations) | tx visible on `/walletsolidity` |
| Duplicates | UNIQUE (network, hash) and (network, hash, log index); upserts | same |
| Reorg | receipt gone or block hash changed → events marked removed, back to PENDING, re-mined events restored | bounded by solidification |
| Replacement | nonce consumed by another tx → REPLACED | n/a (expiry → DROPPED) |

Status model: `CREATED` (prepared, no hash) → `PENDING` → `CONFIRMED` → `FINALIZED` (terminal),
or `FAILED`, `DROPPED`, `REPLACED`. Every transition writes an append-only
`transaction_status_history` row, and user-facing transitions write a `notifications` row
(delivery comes later). If no provider can be read, the status is left unchanged: it is never
upgraded on missing data.

`app/workers/verification.py` re-checks PENDING, CONFIRMED and not-yet-final FAILED transactions
every `VERIFY_INTERVAL_SECONDS`. It claims rows with `FOR UPDATE SKIP LOCKED`, so several copies
can run at once. It also expires prepared intents that were never submitted.

Visibility: you see transactions you submitted and ones whose decoded events touch your
wallets' addresses. Submitting someone else's hash doesn't reveal their record.

## Listeners, reorgs and reconciliation (Phase 4)

`app/services/indexer_service.py`, run by `app/workers/listener.py`, one loop per enabled
network. Listeners only **find candidates**; every one goes through the verification engine.

| | EVM (Ethereum, BSC) | TRON |
|---|---|---|
| What is scanned | `eth_getLogs`: approved contracts, Transfer topic, watched addresses as `from` or `to` (above 300 addresses: all token logs, filtered locally) | every block: `getblock` header + `gettransactioninfobyblocknum` (works on any java-tron node) |
| Range per query | starts at `EVM_LOG_RANGE`, shrinks per provider when refused (learned from messages like "ranges over 100 blocks") | `TRON_BLOCKS_PER_PASS` blocks, 4 requests in flight |
| Consistency | end block hash read before and after the log queries; retried if it changed | each block's `parentHash` must equal the previous block id |
| Early wake-up | WebSocket `newHeads` (optional; never trusted as data) | polling (java-tron has no standard WebSocket) |

Watched addresses are only those whose ownership was **proven by signature** on active
wallets. Registering someone else's address reveals nothing.

Each pass, in one database transaction: lock the cursor row (`FOR UPDATE SKIP LOCKED`: any
number of listener processes, one active per network), check the cursor block's hash, scan,
record a `PENDING` row per new hash (`ON CONFLICT DO NOTHING` on network + hash), store block
hashes, advance the cursor. A provider outage leaves the cursor untouched; the next pass resumes
from it, so nothing is skipped and nothing is invented.

**Reorg rollback**: if the block at the cursor no longer has the stored hash, the listener walks
back through stored hashes (`indexer_blocks`, last 256) to the newest one the chain still agrees
with. Above it, events get `removed_at`, transactions go back to `PENDING` (history row, block
cleared, re-verified first), stored hashes are dropped and the cursor moves back. The next pass
replays the range on the new chain. A `FINALIZED` transaction is never rewritten: a reorg below
finality is recorded as `indexer.finality_violation` for a human.

**Replay**: `indexer_service.replay()` re-scans any range (optionally one address) without moving
the cursor, idempotently. Used by reconciliation and `POST /admin/indexers/{network}/replay`.

**Reconciliation** (`app/workers/reconciliation.py`, every `RECONCILE_INTERVAL_SECONDS`): for each
proven address and approved token, the change in **final** on-chain balance since the last
snapshot must equal incoming minus outgoing indexed events in the same block window. If not,
that window is replayed for the address and compared again. A difference that survives becomes
a `reconciliation_findings` row (for example a token issuer's blacklist burn, which moves a
balance without a Transfer event). Windows larger than the replay cap are flagged rather than
scanned. Reconciliation waits while the listener is behind the final block.

**Idempotency**: events are unique on network + hash + log index and transactions on network +
hash; `POST /transactions/prepare` takes an `Idempotency-Key` header (same key + same body
returns the original intent; a different body is rejected).

## History, health and monitoring (Phase 5)

**History** (`app/services/history_service.py`): the visibility rule is unchanged (submitted by
you, or events touching an address you proved). Filters: network, several statuses, direction,
token contract, wallet, activity time (block time, else record time). Paging is keyset on
(created_at, id) through an opaque `next_cursor`, so new transactions arriving between pages
neither duplicate nor skip rows. Direction uses the chain-derived sender and recipient, falling
back to the prepared intent. Each item carries `is_final`, `finality_mode` and
`confirmations_required`. CSV export streams the same query (5000 rows max) and prefixes cells
starting with `= + - @` so a spreadsheet never evaluates them.

**Heartbeats**: every worker upserts `worker_heartbeats` after each pass (`listener:<network>`,
`verification`, `reconciliation`, `monitor`) with its last result.

**Health**: per network, RPC status (unchanged) plus `indexer`: cursor, lag in blocks and an
estimated lag in seconds (from the chain's typical block time), and `ok / lagging / stalled /
not_running`. The public view omits provider hosts and listener errors.

**Monitoring** (`app/services/monitoring_service.py`, run every minute by `app/workers/monitor.py`):

| Group | Alerts |
|---|---|
| Providers | `network_down` (critical), `network_degraded`, `provider_disabled` (wrong chain id, critical), `provider_lagging` |
| Indexers | `indexer_not_running`, `indexer_stalled` (critical), `indexer_lagging`, `indexer_errors` |
| Workers | `worker_not_running`, `worker_stalled` (critical) |
| Data | `verification_backlog`, `reconciliation_findings`, `finality_violation` (critical), `reorg_detected` (info) |
| Suspicious activity | `login_failures_account` (10 / 15 min, by email hash), `login_failures_ip` (20 / 15 min), `refresh_token_reuse`, `ownership_failures` (10 / 15 min), `dropped_submissions` (20 never-mined hashes / hour) |

One open `system_alerts` row per (code, subject); a condition that clears is resolved and kept
as history. Opening and resolving are posted to `ALERT_WEBHOOK_URL` if set (Slack-compatible
`text` field; the URL itself is never logged or sent). `/metrics` exposes the same state for
Prometheus when `METRICS_TOKEN` is set.

**Request logging**: one access line per request with method, path, status, duration and
request id. No query strings, headers or bodies are logged.

## Seeded registry

| Network | Enabled | Finality policy |
|---|---|---|
| ethereum, ethereum-sepolia | yes | `finalized` block tag (fallback 12 confirmations) |
| tron, tron-nile | yes | solidified blocks (19) |
| bsc, bsc-testnet | **no**, awaiting client approval | 15 confirmations |

Token entries are seeded **disabled and unverified**: test USDT on Sepolia and Nile
(`test_token`, no value), USDT on Ethereum and TRON
(`tether_issued`, 6 decimals) and Binance-Peg BSC-USD (`bridged_pegged`, issued by Binance, not
Tether, 18 decimals). Each must be checked against the issuer's documentation and trusted
explorers before an admin records the verification and enables it.

## Phase plan

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: schema + migrations, auth, sessions, roles, audit, wallet ownership | **done** |
| 2 | Token registry admin flow, chain adapters (primary + backup RPC), on-chain balances | **done** |
| 3 | Verification engine: receipts, Transfer logs, finality, status model, prepare/submit/verify | **done** |
| 4 | Listeners, reconciliation, reorg rollback, idempotent processing | **done** |
| 5 | Transaction history, blockchain health, admin status | **done** |
| 6 | Mobile integration guide and samples (WDK, Trust Wallet Core, WalletConnect, TronLink) | **done** |
| 7 | Acceptance tests on testnets, runbook | **done** |
| + | Web dashboard (`clients/web`): real on-chain balances, history, wallet-signed sends | **done** |
