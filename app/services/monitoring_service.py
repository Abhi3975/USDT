"""Monitoring (spec §8): suspicious activity, provider anomalies and indexer lag.

`evaluate()` turns current state into alert candidates; `sync()` keeps one open SystemAlert per
(code, subject): new conditions open an alert, persisting ones refresh last_seen_at, conditions
that cleared are resolved. Opening and resolving can be posted to an ops webhook.
Nothing here changes balances or transaction statuses.
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import utcnow
from app.models import (
    AuditLog,
    BlockchainNetwork,
    ReconciliationFinding,
    SystemAlert,
    Transaction,
)
from app.models.enums import TxStatus
from app.services import health_service
from app.services.heartbeat_service import age_seconds, all_beats

log = logging.getLogger(__name__)

# Suspicious-activity thresholds (per window).
WINDOW = timedelta(minutes=15)
LOGIN_FAILURES_PER_ACCOUNT = 10
LOGIN_FAILURES_PER_IP = 20
OWNERSHIP_FAILURES_PER_USER = 10
DROPPED_SUBMISSIONS_PER_USER_HOUR = 20
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def _detail(key: str):
    """details ->> 'key' with the key inlined (a constant), so GROUP BY matches the SELECT."""
    assert key.isidentifier()
    return AuditLog.details.op("->>")(literal_column(f"'{key}'"))


@dataclass
class Candidate:
    code: str
    subject: str
    severity: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


async def _network_rules(db: AsyncSession) -> list[Candidate]:
    out: list[Candidate] = []
    for h in await health_service.all_health(db, detail=True):
        if h.status == "disabled":
            continue
        if h.status == "down":
            out.append(
                Candidate(
                    "network_down",
                    h.network,
                    "critical",
                    f"No RPC provider for {h.network} is answering",
                )
            )
        elif h.status == "degraded":
            out.append(
                Candidate(
                    "network_degraded",
                    h.network,
                    "warning",
                    f"{h.network}: {h.providers_ok}/{h.providers_total} providers healthy",
                )
            )
        for p in h.providers or []:
            subject = f"{h.network}/{p.host}"
            if p.disabled:
                out.append(
                    Candidate(
                        "provider_disabled",
                        subject,
                        "critical",
                        f"{p.host} disabled for {h.network}: {p.error}",
                    )
                )
            elif p.lagging:
                out.append(
                    Candidate(
                        "provider_lagging",
                        subject,
                        "warning",
                        f"{p.host} is behind the other providers on {h.network}",
                        {"head": p.head_block, "best_head": h.head_block},
                    )
                )
        ix = h.indexer
        if ix is None:
            continue
        if ix.status == "not_running":
            out.append(
                Candidate(
                    "indexer_not_running",
                    h.network,
                    "critical",
                    f"No listener has run for {h.network}",
                )
            )
        elif ix.status == "stalled":
            out.append(
                Candidate(
                    "indexer_stalled",
                    h.network,
                    "critical",
                    f"The {h.network} listener stopped reporting",
                    {"last_seen_at": ix.last_seen_at.isoformat() if ix.last_seen_at else None},
                )
            )
        elif ix.status == "lagging":
            out.append(
                Candidate(
                    "indexer_lagging",
                    h.network,
                    "warning",
                    f"The {h.network} listener is {ix.lag_blocks} blocks behind",
                    {"lag_blocks": ix.lag_blocks, "lag_seconds": ix.lag_seconds},
                )
            )
        if ix.last_error:
            out.append(
                Candidate(
                    "indexer_errors",
                    h.network,
                    "warning",
                    f"The {h.network} listener's last pass failed",
                    {"error": ix.last_error[:200]},
                )
            )
    return out


async def _worker_rules(db: AsyncSession) -> list[Candidate]:
    s = get_settings()
    beats = await all_beats(db)
    expected = {
        "verification": max(s.heartbeat_stale_seconds, s.verify_interval_seconds * 6),
        "reconciliation": s.reconcile_interval_seconds * 3,
    }
    out = []
    for name, stale_after in expected.items():
        beat = beats.get(name)
        age = age_seconds(beat.last_beat_at) if beat else None
        if beat is None:
            out.append(
                Candidate(
                    "worker_not_running", name, "warning", f"The {name} worker has never reported"
                )
            )
        elif age is not None and age > stale_after:
            out.append(
                Candidate(
                    "worker_stalled",
                    name,
                    "critical",
                    f"The {name} worker last reported {int(age)}s ago",
                )
            )
    return out


async def _data_rules(db: AsyncSession) -> list[Candidate]:
    s = get_settings()
    now = utcnow()
    out = []
    old = now - timedelta(seconds=s.verification_backlog_alert_seconds)
    rows = await db.execute(
        select(BlockchainNetwork.key, func.count())
        .join(Transaction, Transaction.network_id == BlockchainNetwork.id)
        .where(
            Transaction.status == TxStatus.PENDING,
            Transaction.tx_hash.is_not(None),
            Transaction.created_at < old,
        )
        .group_by(BlockchainNetwork.key)
    )
    for key, n in rows:
        out.append(
            Candidate(
                "verification_backlog",
                key,
                "warning",
                f"{n} transaction(s) on {key} pending for over "
                f"{s.verification_backlog_alert_seconds // 60} min",
                {"count": n},
            )
        )
    findings = (
        await db.scalar(select(func.count()).where(ReconciliationFinding.status == "open")) or 0
    )
    if findings:
        out.append(
            Candidate(
                "reconciliation_findings",
                "all",
                "warning",
                f"{findings} unexplained balance change(s) need review",
                {"count": findings},
            )
        )
    violations = (
        await db.scalar(
            select(func.count()).where(
                AuditLog.action == "indexer.finality_violation",
                AuditLog.created_at > now - timedelta(days=7),
            )
        )
        or 0
    )
    if violations:
        out.append(
            Candidate(
                "finality_violation",
                "all",
                "critical",
                f"{violations} reorg(s) below the finality line in the last 7 days",
                {"count": violations},
            )
        )
    reorgs = await db.execute(
        select(_detail("network"), func.count())
        .where(AuditLog.action == "indexer.reorg", AuditLog.created_at > now - timedelta(hours=1))
        .group_by(_detail("network"))
    )
    for key, n in reorgs:
        out.append(
            Candidate(
                "reorg_detected",
                key or "unknown",
                "info",
                f"{n} chain reorganisation(s) on {key} in the last hour",
                {"count": n},
            )
        )
    return out


async def _suspicious_rules(db: AsyncSession) -> list[Candidate]:
    now = utcnow()
    since = now - WINDOW
    out = []
    by_account = await db.execute(
        select(_detail("email_hash"), func.count())
        .where(
            AuditLog.action == "auth.login.failure",
            AuditLog.created_at > since,
            _detail("email_hash").is_not(None),
        )
        .group_by(_detail("email_hash"))
        .having(func.count() >= LOGIN_FAILURES_PER_ACCOUNT)
    )
    for email_hash, n in by_account:
        out.append(
            Candidate(
                "login_failures_account",
                f"account:{email_hash}",
                "warning",
                f"{n} failed logins for one account in 15 min",
                {"count": n},
            )
        )
    by_ip = await db.execute(
        select(func.host(AuditLog.ip_address), func.count())
        .where(
            AuditLog.action == "auth.login.failure",
            AuditLog.created_at > since,
            AuditLog.ip_address.is_not(None),
        )
        .group_by(func.host(AuditLog.ip_address))
        .having(func.count() >= LOGIN_FAILURES_PER_IP)
    )
    for ip, n in by_ip:
        out.append(
            Candidate(
                "login_failures_ip",
                f"ip:{ip}",
                "warning",
                f"{n} failed logins from one IP in 15 min",
                {"count": n},
            )
        )
    reuse = await db.execute(
        select(AuditLog.actor_user_id, func.count())
        .where(
            AuditLog.action == "auth.refresh.reuse_detected",
            AuditLog.created_at > now - timedelta(hours=24),
        )
        .group_by(AuditLog.actor_user_id)
    )
    for user_id, n in reuse:
        out.append(
            Candidate(
                "refresh_token_reuse",
                f"user:{user_id}",
                "warning",
                "A revoked refresh token was reused (possible token theft); the session was ended",
                {"count": n},
            )
        )
    ownership = await db.execute(
        select(AuditLog.actor_user_id, func.count())
        .where(AuditLog.action == "wallet.ownership.failed", AuditLog.created_at > since)
        .group_by(AuditLog.actor_user_id)
        .having(func.count() >= OWNERSHIP_FAILURES_PER_USER)
    )
    for user_id, n in ownership:
        out.append(
            Candidate(
                "ownership_failures",
                f"user:{user_id}",
                "warning",
                f"{n} failed wallet ownership proofs in 15 min",
                {"count": n},
            )
        )
    dropped = await db.execute(
        select(Transaction.submitted_by_user_id, func.count())
        .where(
            Transaction.status == TxStatus.DROPPED,
            Transaction.submitted_at.is_not(None),
            Transaction.created_at > now - timedelta(hours=1),
        )
        .group_by(Transaction.submitted_by_user_id)
        .having(func.count() >= DROPPED_SUBMISSIONS_PER_USER_HOUR)
    )
    for user_id, n in dropped:
        out.append(
            Candidate(
                "dropped_submissions",
                f"user:{user_id}",
                "warning",
                f"{n} submitted hashes never appeared on chain in the last hour",
                {"count": n},
            )
        )
    return out


async def evaluate(db: AsyncSession) -> list[Candidate]:
    found = (
        await _network_rules(db)
        + await _worker_rules(db)
        + await _data_rules(db)
        + await _suspicious_rules(db)
    )
    return sorted(found, key=lambda c: (SEVERITY_ORDER[c.severity], c.code, c.subject))


async def _notify(event: str, alert: SystemAlert) -> None:
    url = get_settings().alert_webhook_url
    if url is None:
        return
    text = f"[{alert.severity.upper()}] {event}: {alert.message}"
    payload = {
        "text": text,
        "event": event,
        "code": alert.code,
        "subject": alert.subject,
        "severity": alert.severity,
        "message": alert.message,
        "details": alert.details,
        "first_seen_at": alert.first_seen_at.isoformat(),
    }
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.post(url.get_secret_value(), json=payload)
            r.raise_for_status()
    except httpx.HTTPError as exc:  # never let alert delivery break monitoring
        log.warning("alert webhook failed: %s", type(exc).__name__)


async def sync(db: AsyncSession, candidates: list[Candidate]) -> tuple[int, int]:
    """Persist the evaluation. Returns (opened, resolved)."""
    now = utcnow()
    open_rows = {
        (a.code, a.subject): a
        for a in await db.scalars(
            select(SystemAlert).where(SystemAlert.resolved_at.is_(None)).with_for_update()
        )
    }
    opened: list[SystemAlert] = []
    seen = set()
    for c in candidates:
        key = (c.code, c.subject)
        seen.add(key)
        row = open_rows.get(key)
        if row is None:
            row = SystemAlert(
                code=c.code,
                subject=c.subject,
                severity=c.severity,
                message=c.message,
                details=c.details,
                first_seen_at=now,
                last_seen_at=now,
            )
            db.add(row)
            opened.append(row)
        else:
            row.last_seen_at, row.message, row.details, row.severity = (
                now,
                c.message,
                c.details,
                c.severity,
            )
    resolved = [a for k, a in open_rows.items() if k not in seen]
    for a in resolved:
        a.resolved_at = now
    await db.commit()
    for a in opened:
        log.warning("alert opened: %s %s %s", a.severity, a.code, a.subject)
        await _notify("opened", a)
    for a in resolved:
        log.info("alert resolved: %s %s", a.code, a.subject)
        await _notify("resolved", a)
    return len(opened), len(resolved)


async def run_once(db: AsyncSession) -> tuple[int, int, int]:
    candidates = await evaluate(db)
    opened, resolved = await sync(db, candidates)
    return len(candidates), opened, resolved
