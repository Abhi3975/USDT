"""Admin system overview and Prometheus metrics."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import utcnow
from app.models import Notification, ReconciliationFinding, SystemAlert, Transaction
from app.models.enums import NotificationStatus, TxStatus
from app.schemas.monitoring import AlertOut, Backlog, SystemStatus, WorkerOut
from app.services import health_service
from app.services.heartbeat_service import age_seconds, all_beats
from app.services.monitoring_service import SEVERITY_ORDER


def alert_out(a: SystemAlert) -> AlertOut:
    return AlertOut(
        id=a.id,
        code=a.code,
        subject=a.subject,
        severity=a.severity,
        message=a.message,
        details=a.details,
        first_seen_at=a.first_seen_at,
        last_seen_at=a.last_seen_at,
        resolved_at=a.resolved_at,
    )


async def system_status(db: AsyncSession) -> SystemStatus:
    now = utcnow()
    networks = await health_service.all_health(db, detail=True)
    beats = await all_beats(db)
    workers = [
        WorkerOut(
            name=b.name,
            instance=b.instance,
            last_beat_at=b.last_beat_at,
            age_seconds=round(age_seconds(b.last_beat_at, now) or 0.0, 1),
            details=b.details,
        )
        for b in sorted(beats.values(), key=lambda b: b.name)
    ]
    by_status = dict(
        (
            await db.execute(select(Transaction.status, func.count()).group_by(Transaction.status))
        ).all()
    )
    oldest = await db.scalar(
        select(func.min(Transaction.created_at)).where(
            Transaction.status == TxStatus.PENDING, Transaction.tx_hash.is_not(None)
        )
    )
    undelivered = (
        await db.scalar(
            select(func.count()).where(Notification.delivery_status != NotificationStatus.SENT)
        )
        or 0
    )
    findings = (
        await db.scalar(select(func.count()).where(ReconciliationFinding.status == "open")) or 0
    )
    alerts = sorted(
        await db.scalars(select(SystemAlert).where(SystemAlert.resolved_at.is_(None))),
        key=lambda a: (SEVERITY_ORDER.get(a.severity, 9), a.code, a.subject),
    )
    worst = alerts[0].severity if alerts else None
    return SystemStatus(
        status="critical" if worst == "critical" else "warning" if worst == "warning" else "ok",
        checked_at=now,
        networks=networks,
        workers=workers,
        backlog=Backlog(
            pending=by_status.get(TxStatus.PENDING, 0),
            pending_oldest_seconds=round(age_seconds(oldest, now), 1) if oldest else None,
            confirmed_awaiting_finality=by_status.get(TxStatus.CONFIRMED, 0),
            prepared_open=by_status.get(TxStatus.CREATED, 0),
            notifications_undelivered=undelivered,
        ),
        transactions_by_status={s.value: by_status.get(s, 0) for s in TxStatus},
        reconciliation_findings_open=findings,
        alerts=[alert_out(a) for a in alerts],
    )


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


async def prometheus(db: AsyncSession) -> str:
    st = await system_status(db)
    lines: list[str] = []

    def metric(name: str, help_: str, kind: str, samples: list[tuple[dict[str, str], float]]):
        lines.append(f"# HELP {name} {help_}")
        lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            lab = ",".join(f'{k}="{_label(v)}"' for k, v in labels.items())
            lines.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

    nets = [n for n in st.networks if n.status != "disabled"]
    metric(
        "usdt_network_up",
        "1 if at least one RPC provider answers",
        "gauge",
        [({"network": n.network}, 0 if n.status == "down" else 1) for n in nets],
    )
    metric(
        "usdt_rpc_providers_ok",
        "Healthy RPC providers",
        "gauge",
        [({"network": n.network}, n.providers_ok) for n in nets],
    )
    metric(
        "usdt_indexer_lag_blocks",
        "Listener cursor behind chain head",
        "gauge",
        [
            ({"network": n.network}, n.indexer.lag_blocks)
            for n in nets
            if n.indexer and n.indexer.lag_blocks is not None
        ],
    )
    metric(
        "usdt_worker_heartbeat_age_seconds",
        "Seconds since a worker last reported",
        "gauge",
        [({"worker": w.name}, w.age_seconds) for w in st.workers],
    )
    metric(
        "usdt_transactions",
        "Transactions by status",
        "gauge",
        [({"status": k}, v) for k, v in st.transactions_by_status.items()],
    )
    metric(
        "usdt_pending_oldest_seconds",
        "Age of the oldest pending transaction",
        "gauge",
        [({}, st.backlog.pending_oldest_seconds or 0)],
    )
    metric(
        "usdt_reconciliation_findings_open",
        "Open reconciliation findings",
        "gauge",
        [({}, st.reconciliation_findings_open)],
    )
    counts = {"critical": 0, "warning": 0, "info": 0}
    for a in st.alerts:
        counts[a.severity] = counts.get(a.severity, 0) + 1
    metric(
        "usdt_alerts_active",
        "Open monitoring alerts",
        "gauge",
        [({"severity": k}, v) for k, v in counts.items()],
    )
    return "\n".join(lines) + "\n"
