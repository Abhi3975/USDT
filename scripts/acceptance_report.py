"""Run the spec §11 acceptance suite on live testnets and write docs/acceptance-report.md.

    uv run python scripts/acceptance_report.py           # full run (needs node + npm install)
    uv run python scripts/acceptance_report.py -k ac03   # a subset; extra args go to pytest

Each criterion is run once per supported network against public testnet RPC endpoints, and its
evidence (hashes, blocks, amounts) is written next to the result. The deterministic tests that
cover the same criterion offline (fake chain, every run in CI) are listed too.
"""

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
JUNIT = BUILD / "acceptance.xml"
EVIDENCE = BUILD / "acceptance-evidence.json"
OUT = ROOT / "docs" / "acceptance-report.md"

CRITERIA = {
    "ac01": (
        "Wallet creation",
        "Keys generated locally; recovery flow tested; no secret reaches backend.",
        ["test_tron_connect_and_verify", "test_evm_connect_and_verify"],
    ),
    "ac02": (
        "Wallet connection",
        "Supported wallet connects and ownership challenge verifies.",
        [
            "test_wrong_signer_then_lockout",
            "test_signature_over_a_different_message_fails",
            "test_challenge_is_single_use",
            "test_expired_challenge",
            "test_other_users_challenge_is_invisible",
        ],
    ),
    "ac03": (
        "Balance retrieval",
        "API result matches on-chain balance at the reported block.",
        [
            "test_balance_pinned_to_reported_block",
            "test_tron_bracketed_read",
            "test_tron_retries_when_a_block_lands_mid_read",
            "test_final_commitment_uses_finalized_tag",
        ],
    ),
    "ac04": (
        "Token authenticity",
        "Unapproved or wrong-network contract is rejected or clearly classified.",
        [
            "test_unapproved_contract_rejected",
            "test_unapproved_token_transfer_is_failed",
            "test_database_refuses_to_enable_unverified_token",
            "test_bsc_token_on_disabled_network_never_served",
            "test_decimals_mismatch_withholds_balance",
        ],
    ),
    "ac05": (
        "Incoming transfer",
        "Correct Transfer event is detected and independently verified.",
        [
            "test_listener_finds_incoming_transfer_and_verifies_it",
            "test_listener_ignores_unwatched_and_unapproved",
            "test_unverified_address_is_not_watched_or_visible",
            "test_reconciliation_repairs_a_missed_transfer",
        ],
    ),
    "ac06": (
        "Outgoing transfer",
        "Wallet approval required; backend verifies actual on-chain result.",
        [
            "test_full_lifecycle_derived_from_chain",
            "test_tron_lifecycle",
            "test_submit_against_intent_must_match",
            "test_prepare_returns_unsigned_call_and_records_intent",
        ],
    ),
    "ac07": (
        "Failed transaction",
        "Failed/reverted transaction is never shown as successful.",
        [
            "test_reverted_transaction_is_failed",
            "test_tron_revert_and_out_of_energy",
            "test_evm_reverted_has_no_transfers",
            "test_unknown_hash_stays_pending_then_drops",
        ],
    ),
    "ac08": (
        "Duplicate processing",
        "Repeated event or API request does not create duplicate records.",
        [
            "test_duplicate_submission_is_idempotent",
            "test_processing_is_idempotent",
            "test_duplicate_transfer_event_rejected_by_db",
            "test_prepare_idempotency_key",
            "test_second_listener_skips_locked_network",
        ],
    ),
    "ac09": (
        "RPC outage",
        "Retries safely; no false success; indexer resumes from persisted cursor.",
        [
            "test_failover_to_backup_provider",
            "test_all_providers_down",
            "test_chain_down_on_submit_defers",
            "test_outage_resumes_from_cursor",
            "test_wrong_chain_endpoint_is_disabled",
        ],
    ),
    "ac10": (
        "Reorganisation",
        "Affected events/statuses are reconciled and corrected.",
        [
            "test_reorg_rolls_back_and_replays",
            "test_reorg_removes_then_remines",
            "test_reorg_never_rewrites_finalized",
            "test_reorg_ancestor_is_newest_matching_block",
            "test_non_canonical_block_never_confirms",
            "test_evm_receipt_from_orphaned_block_is_not_canonical",
        ],
    ),
    "ac11": (
        "Access control",
        "Users cannot read or modify another user's private application records.",
        [
            "test_other_user_cannot_see_or_verify_my_transaction",
            "test_ownership_isolation",
            "test_resubmitting_another_users_hash_leaks_nothing",
            "test_cannot_revoke_someone_elses_session",
            "test_admin_endpoints_require_admin",
        ],
    ),
    "ac12": (
        "Amount precision",
        "No floating-point rounding; raw units and decimals are correct.",
        [
            "test_format_units",
            "test_prepare_validation",
            "test_balance_from_chain_with_full_context",
        ],
    ),
}
NOTES = {
    "ac06": "Needs a funded test wallet: the demo wallet's addresses are named in the BLOCKED "
    "reason. Fund them from the Sepolia and Nile faucets and rerun.",
    "ac10": "Public testnets cannot be made to reorganise on demand. The live drill rewrites the "
    "backend's stored hashes for its last indexed blocks (as if it had followed a fork) and checks "
    "that the listener detects the divergence against the real chain, rolls back and re-scans to "
    "the canonical hashes. Status corrections are proven by the deterministic tests listed.",
}
NETWORKS = ["ethereum-sepolia", "tron-nile"]
ICON = {"passed": "PASS", "failed": "**FAIL**", "error": "**ERROR**", "skipped": "BLOCKED"}


def run(extra: list[str]) -> int:
    BUILD.mkdir(exist_ok=True)
    EVIDENCE.unlink(missing_ok=True)
    env = {**os.environ, "RUN_ACCEPTANCE": "1", "ACCEPTANCE_EVIDENCE": str(EVIDENCE)}
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests/acceptance",
        "-v",
        "-rs",
        f"--junitxml={JUNIT}",
        *extra,
    ]
    return subprocess.call(cmd, cwd=ROOT, env=env)  # noqa: S603


def results() -> dict[tuple[str, str], tuple[str, str]]:
    out = {}
    for case in ET.parse(JUNIT).getroot().iter("testcase"):  # noqa: S314  (our own pytest junit file)
        name = case.get("name")  # test_ac03_balance_matches_chain[tron-nile]
        crit, net = name.split("_")[1], name[name.index("[") + 1 : -1]
        state, note = "passed", ""
        for tag in ("failure", "error", "skipped"):
            el = case.find(tag)
            if el is not None:
                state = {"failure": "failed"}.get(tag, tag)
                note = (el.get("message") or "").splitlines()[0][:200]
        out[(crit, net)] = (state, note)
    return out


def write(res: dict, code: int) -> None:
    evidence = json.loads(EVIDENCE.read_text()) if EVIDENCE.exists() else []
    by = {}
    for e in evidence:
        crit = e["test"].split("::")[-1].split("_")[1]
        by.setdefault((crit, e.get("network")), []).append(
            {k: v for k, v in e.items() if k not in ("test", "network")}
        )
    commit = subprocess.run(  # noqa: S603  (fixed git command)
        [shutil.which("git") or "git", "rev-parse", "--short", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = subprocess.run(  # noqa: S603  (fixed git command)
        [shutil.which("git") or "git", "status", "--porcelain"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if dirty:
        commit += " plus uncommitted changes"
    ran = datetime.fromtimestamp(JUNIT.stat().st_mtime, UTC)
    lines = [
        "# Acceptance report (spec §11)",
        "",
        f"Run {ran:%Y-%m-%d %H:%M} UTC on commit `{commit}` against public testnets "
        "(Ethereum Sepolia, TRON Nile). BSC is not enabled (awaiting client approval), "
        "so it is not tested.",
        "",
        "Every value the backend reported was checked against an independent chain reader "
        "(`tests/acceptance/chains.py`), not against the backend itself. "
        "Wallet operations ran through the mobile reference client "
        "(`clients/typescript`, Tether WDK).",
        "",
        "Regenerate: `uv run python scripts/acceptance_report.py`",
        "",
        "## Summary",
        "",
        "| # | Criterion | " + " | ".join(NETWORKS) + " |",
        "|---|---|" + "---|" * len(NETWORKS),
    ]
    for crit, (title, _, _) in CRITERIA.items():
        cells = [ICON.get(res.get((crit, n), ("not run", ""))[0], "not run") for n in NETWORKS]
        lines.append(f"| {crit[2:]} | {title} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "BLOCKED = could not run in this environment (reason given below); not a pass.",
        "",
    ]
    for crit, (title, criterion, offline) in CRITERIA.items():
        lines += [f"## {crit[2:]}. {title}", "", f"> {criterion}", ""]
        if crit in NOTES:
            lines += [f"*Note:* {NOTES[crit]}", ""]
        for n in NETWORKS:
            state, note = res.get((crit, n), ("not run", ""))
            lines.append(f"**{n}: {ICON.get(state, state)}**" + (f" ({note})" if note else ""))
            lines.append("")
            for ev in by.get((crit, n), []):
                lines.append("```json")
                lines.append(json.dumps(ev, indent=2, default=str))
                lines.append("```")
                lines.append("")
        lines += [
            "Deterministic coverage (runs offline in every CI build): "
            + ", ".join(f"`{t}`" for t in offline),
            "",
        ]
    OUT.write_text("\n".join(lines))
    print(f"wrote {OUT.relative_to(ROOT)} (pytest exit {code})")


if __name__ == "__main__":
    args = sys.argv[1:]
    code = 0 if "--report-only" in args else run(args)
    if JUNIT.exists():
        write(results(), code)
    sys.exit(code)
