# Acceptance report (spec §11)

Run 2026-12-21 16:33 UTC on commit `0e74d6c plus uncommitted changes` against public testnets (Ethereum Sepolia, TRON Nile). BSC is not enabled (awaiting client approval), so it is not tested.

Every value the backend reported was checked against an independent chain reader (`tests/acceptance/chains.py`), not against the backend itself. Wallet operations ran through the mobile reference client (`clients/typescript`, Tether WDK).

Regenerate: `uv run python scripts/acceptance_report.py`

## Summary

| # | Criterion | ethereum-sepolia | tron-nile |
|---|---|---|---|
| 01 | Wallet creation | PASS | PASS |
| 02 | Wallet connection | PASS | PASS |
| 03 | Balance retrieval | PASS | PASS |
| 04 | Token authenticity | PASS | PASS |
| 05 | Incoming transfer | PASS | PASS |
| 06 | Outgoing transfer | BLOCKED | BLOCKED |
| 07 | Failed transaction | PASS | PASS |
| 08 | Duplicate processing | PASS | PASS |
| 09 | RPC outage | PASS | PASS |
| 10 | Reorganisation | PASS | PASS |
| 11 | Access control | PASS | PASS |
| 12 | Amount precision | PASS | PASS |

BLOCKED = could not run in this environment (reason given below); not a pass.

## 01. Wallet creation

> Keys generated locally; recovery flow tested; no secret reaches backend.

**ethereum-sepolia: PASS**

```json
{
  "address": "0xAfdDc43440271136aBA5920A5bF18eAfBe649a85",
  "requests_inspected": 6,
  "tables_scanned": 20,
  "secrets_checked": [
    "recovery phrase",
    "phrase fragment",
    "EVM private key",
    "TRON private key"
  ],
  "derivation": [
    "m/44'/60'/0'/0/0",
    "m/44'/195'/0'/0/0"
  ]
}
```

**tron-nile: PASS**

```json
{
  "address": "TE18AfTdyhQ5KJY5oG9GigcHdQXFHHxr4h",
  "requests_inspected": 6,
  "tables_scanned": 20,
  "secrets_checked": [
    "recovery phrase",
    "phrase fragment",
    "EVM private key",
    "TRON private key"
  ],
  "derivation": [
    "m/44'/60'/0'/0/0",
    "m/44'/195'/0'/0/0"
  ]
}
```

Deterministic coverage (runs offline in every CI build): `test_tron_connect_and_verify`, `test_evm_connect_and_verify`

## 02. Wallet connection

> Supported wallet connects and ownership challenge verifies.

**ethereum-sepolia: PASS**

```json
{
  "address": "0x99d74aC91d31008fD8187e028D9cBccF3F0AF592",
  "signing_method": "eip191_personal_sign",
  "refused": [
    "signature from another key",
    "replayed signature",
    "expired challenge"
  ]
}
```

**tron-nile: PASS**

```json
{
  "address": "TDNttvD8iGHeYYTKypjVspoTZxwjVzQUeU",
  "signing_method": "tron_sign_message_v2",
  "refused": [
    "signature from another key",
    "replayed signature",
    "expired challenge"
  ]
}
```

Deterministic coverage (runs offline in every CI build): `test_wrong_signer_then_lockout`, `test_signature_over_a_different_message_fails`, `test_challenge_is_single_use`, `test_expired_challenge`, `test_other_users_challenge_is_invisible`

## 03. Balance retrieval

> API result matches on-chain balance at the reported block.

**ethereum-sepolia: PASS**

```json
{
  "holder": "0x3d6437e5e6127949C97d9D7Cebbf23Ccfe2cD94F",
  "block": 12384064,
  "api_raw": "1000001",
  "chain_raw": "1000001",
  "independent_reader": [
    "https://sepolia.drpc.org",
    "https://ethereum-sepolia-rpc.publicnode.com"
  ]
}
```

**tron-nile: PASS**

```json
{
  "holder": "TGtU52h8P1brreDXXDJJrfzSgjCvmZbWJo",
  "block": 73773072,
  "api_raw": "757500000",
  "chain_raw": "757500000",
  "independent_reader": "https://nile.trongrid.io"
}
```

Deterministic coverage (runs offline in every CI build): `test_balance_pinned_to_reported_block`, `test_tron_bracketed_read`, `test_tron_retries_when_a_block_lands_mid_read`, `test_final_commitment_uses_finalized_tag`

## 04. Token authenticity

> Unapproved or wrong-network contract is rejected or clearly classified.

**ethereum-sepolia: PASS**

```json
{
  "refused_balance_queries": {
    "unapproved contract": "token_not_approved",
    "mainnet USDT on a testnet": "token_not_approved",
    "other network's contract": "invalid_address"
  },
  "unapproved_contract": "0x4eef93356089c7997528b764cbd937416c259d61",
  "unapproved_tx": "0x4d7b594fada0e5d7e4dfea814e3b449edba0a228c77c298ba98a84fc4bfe70d4",
  "unapproved_tx_status": "FAILED",
  "failure_reason": "transaction succeeded but contains no transfer of an approved token",
  "enable_unverified": "token_not_verified"
}
```

**tron-nile: PASS**

```json
{
  "refused_balance_queries": {
    "unapproved contract": "token_not_approved",
    "mainnet USDT on a testnet": "token_not_approved",
    "other network's contract": "invalid_address"
  },
  "unapproved_contract": "TKAu4PyD2fiH5m1ux8C19Dgy33N9fjvUDT",
  "unapproved_tx": "7ebdd513ee2c16c00dbc8c780806dd30cfef0781223cbc9c0338a12ab8ac5c9c",
  "unapproved_tx_status": "FAILED",
  "failure_reason": "transaction succeeded but contains no transfer of an approved token",
  "enable_unverified": "token_not_verified"
}
```

Deterministic coverage (runs offline in every CI build): `test_unapproved_contract_rejected`, `test_unapproved_token_transfer_is_failed`, `test_database_refuses_to_enable_unverified_token`, `test_bsc_token_on_disabled_network_never_served`, `test_decimals_mismatch_withholds_balance`

## 05. Incoming transfer

> Correct Transfer event is detected and independently verified.

**ethereum-sepolia: PASS**

```json
{
  "tx_hash": "0x271c6e264ac0debfa0f26cd3e8204a1b0024e4b6f10b844573b367ad26ba70c2",
  "block": 12379102,
  "amount_raw": "1000001",
  "status": "FINALIZED",
  "recipient": "0x3d6437e5e6127949c97d9d7cebbf23ccfe2cd94f",
  "source": "listener scan, cross-checked with independent event read"
}
```

**tron-nile: PASS**

```json
{
  "tx_hash": "7f369e03d462fee2361670b5a30b243aed349270ff7e534d9533310ecd4b36aa",
  "block": 73772928,
  "amount_raw": "1500000",
  "status": "FINALIZED",
  "recipient": "TGtU52h8P1brreDXXDJJrfzSgjCvmZbWJo",
  "source": "listener scan, cross-checked with independent event read"
}
```

Deterministic coverage (runs offline in every CI build): `test_listener_finds_incoming_transfer_and_verifies_it`, `test_listener_ignores_unwatched_and_unapproved`, `test_unverified_address_is_not_watched_or_visible`, `test_reconciliation_repairs_a_missed_transfer`

## 06. Outgoing transfer

> Wallet approval required; backend verifies actual on-chain result.

*Note:* Needs a funded test wallet: the demo wallet's addresses are named in the BLOCKED reason. Fund them from the Sepolia and Nile faucets and rerun.

**ethereum-sepolia: BLOCKED** (BLOCKED: fund 0x89D5CFA284A172D0d266560be1945F1a9FC8b0AF on ethereum-sepolia (test USDT 0, native 0))

**tron-nile: BLOCKED** (BLOCKED: fund TN64bfPanMHV37moNB7ZBKCJXYPGUe9jrc on tron-nile (test USDT 0, native 0))

Deterministic coverage (runs offline in every CI build): `test_full_lifecycle_derived_from_chain`, `test_tron_lifecycle`, `test_submit_against_intent_must_match`, `test_prepare_returns_unsigned_call_and_records_intent`

## 07. Failed transaction

> Failed/reverted transaction is never shown as successful.

**ethereum-sepolia: PASS**

```json
{
  "tx_hash": "0xbf8e96f1156c24dc2a4e279184816cdf98f78526b564077012dadb36bb22517e",
  "block": 12383966,
  "chain_result": "reverted",
  "status": "FAILED",
  "failure_reason": "execution reverted (receipt status 0)"
}
```

**tron-nile: PASS**

```json
{
  "tx_hash": "aae2bfda18b538407d56a7e7b12f0a6a05740bfa3047555160d32c003e3524ef",
  "block": 73772899,
  "chain_result": "REVERT",
  "status": "FAILED",
  "failure_reason": "REVERT: REVERT opcode executed"
}
```

Deterministic coverage (runs offline in every CI build): `test_reverted_transaction_is_failed`, `test_tron_revert_and_out_of_energy`, `test_evm_reverted_has_no_transfers`, `test_unknown_hash_stays_pending_then_drops`

## 08. Duplicate processing

> Repeated event or API request does not create duplicate records.

**ethereum-sepolia: PASS**

```json
{
  "tx_hash": "0x271c6e264ac0debfa0f26cd3e8204a1b0024e4b6f10b844573b367ad26ba70c2",
  "records": 1,
  "events": 1,
  "repeats": [
    "submit x4 (incl. case variant)",
    "verify x3",
    "listener replay x2"
  ],
  "prepare": "skipped (no funded wallet)",
  "first_status": "FINALIZED"
}
```

**tron-nile: PASS**

```json
{
  "tx_hash": "7f369e03d462fee2361670b5a30b243aed349270ff7e534d9533310ecd4b36aa",
  "records": 1,
  "events": 1,
  "repeats": [
    "submit x4 (incl. case variant)",
    "verify x3",
    "listener replay x2"
  ],
  "prepare": "skipped (no funded wallet)",
  "first_status": "FINALIZED"
}
```

Deterministic coverage (runs offline in every CI build): `test_duplicate_submission_is_idempotent`, `test_processing_is_idempotent`, `test_duplicate_transfer_event_rejected_by_db`, `test_prepare_idempotency_key`, `test_second_listener_skips_locked_network`

## 09. RPC outage

> Retries safely; no false success; indexer resumes from persisted cursor.

**ethereum-sepolia: PASS**

```json
{
  "failover_balance_raw": "1000001",
  "all_down": "503 chain_unavailable",
  "pending_kept": true,
  "cursor_held_at": 12379099,
  "resumed_from": 12379100,
  "final_status": "FINALIZED"
}
```

**tron-nile: PASS**

```json
{
  "failover_balance_raw": "763500000",
  "all_down": "503 chain_unavailable",
  "pending_kept": true,
  "cursor_held_at": 73772925,
  "resumed_from": 73772926,
  "final_status": "FINALIZED"
}
```

Deterministic coverage (runs offline in every CI build): `test_failover_to_backup_provider`, `test_all_providers_down`, `test_chain_down_on_submit_defers`, `test_outage_resumes_from_cursor`, `test_wrong_chain_endpoint_is_disabled`

## 10. Reorganisation

> Affected events/statuses are reconciled and corrected.

*Note:* Public testnets cannot be made to reorganise on demand. The live drill rewrites the backend's stored hashes for its last indexed blocks (as if it had followed a fork) and checks that the listener detects the divergence against the real chain, rolls back and re-scans to the canonical hashes. Status corrections are proven by the deterministic tests listed.

**ethereum-sepolia: PASS**

```json
{
  "forged_blocks": "12381096..12381098",
  "detected_depth": 128,
  "rescanned_and_matching_chain": 0,
  "final_transfer_unchanged": "0x271c6e264ac0debfa0f26cd3e8204a1b0024e4b6f10b844573b367ad26ba70c2"
}
```

**tron-nile: PASS**

```json
{
  "forged_blocks": "73772942..73772944",
  "detected_depth": 3,
  "rescanned_and_matching_chain": 3,
  "final_transfer_unchanged": "7f369e03d462fee2361670b5a30b243aed349270ff7e534d9533310ecd4b36aa"
}
```

Deterministic coverage (runs offline in every CI build): `test_reorg_rolls_back_and_replays`, `test_reorg_removes_then_remines`, `test_reorg_never_rewrites_finalized`, `test_reorg_ancestor_is_newest_matching_block`, `test_non_canonical_block_never_confirms`, `test_evm_receipt_from_orphaned_block_is_not_canonical`

## 11. Access control

> Users cannot read or modify another user's private application records.

**ethereum-sepolia: PASS**

```json
{
  "refused": {
    "read transaction": 404,
    "read wallet": 404,
    "wallet balances": 404,
    "disconnect wallet": 404,
    "submit with their wallet": 404,
    "history filtered by their wallet": 404,
    "admin status": 403,
    "admin audit logs": 403,
    "no token": 401,
    "mark their notification read": 404
  }
}
```

**tron-nile: PASS**

```json
{
  "refused": {
    "read transaction": 404,
    "read wallet": 404,
    "wallet balances": 404,
    "disconnect wallet": 404,
    "submit with their wallet": 404,
    "history filtered by their wallet": 404,
    "admin status": 403,
    "admin audit logs": 403,
    "no token": 401,
    "mark their notification read": 404
  }
}
```

Deterministic coverage (runs offline in every CI build): `test_other_user_cannot_see_or_verify_my_transaction`, `test_ownership_isolation`, `test_resubmitting_another_users_hash_leaks_nothing`, `test_cannot_revoke_someone_elses_session`, `test_admin_endpoints_require_admin`

## 12. Amount precision

> No floating-point rounding; raw units and decimals are correct.

**ethereum-sepolia: PASS**

```json
{
  "transfers": [
    {
      "tx_hash": "0x07a19bfcc834e8337f0e3f7d7db84b75f4c1a7d7976a52c375c7cecd73c72c02",
      "events": [
        "294892622848",
        "547312003389"
      ],
      "api_events": [
        "294892.622848",
        "547312.003389"
      ]
    },
    {
      "tx_hash": "0x07a19bfcc834e8337f0e3f7d7db84b75f4c1a7d7976a52c375c7cecd73c72c02",
      "events": [
        "294892622848",
        "547312003389"
      ],
      "api_events": [
        "294892.622848",
        "547312.003389"
      ]
    }
  ],
  "balance": {
    "raw": "153536954908805",
    "formatted": "153536954.908805",
    "decimals": 6
  }
}
```

**tron-nile: PASS**

```json
{
  "transfers": [
    {
      "tx_hash": "d97f161a1f15f1febbf5c1e0b6f2b3bb130c741cd9642e4fc9d1be27e85c563e",
      "events": [
        "1234567"
      ],
      "api_events": [
        "1.234567"
      ]
    },
    {
      "tx_hash": "f9693dc981534caa64d6edfe4b2aa6ad9f5ea431ab94da1accf47f3e8cf86535",
      "events": [
        "1020250"
      ],
      "api_events": [
        "1.02025"
      ]
    }
  ],
  "balance": {
    "raw": "5000000000",
    "formatted": "5000.00",
    "decimals": 6
  }
}
```

Deterministic coverage (runs offline in every CI build): `test_format_units`, `test_prepare_validation`, `test_balance_from_chain_with_full_context`
