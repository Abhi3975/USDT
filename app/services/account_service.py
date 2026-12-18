"""User-facing views of their own account activity: security events and notifications."""

import uuid

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import not_found
from app.core.security import utcnow
from app.models import AuditLog, Notification
from app.schemas.account import NotificationOut, SecurityEventOut

# Only these audit actions are shown to the user, and only these detail keys (no internal ids,
# hashes or anything about other users).
USER_VISIBLE_PREFIXES = ("auth.", "wallet.")
SAFE_DETAIL_KEYS = {
    "reason",
    "network",
    "address",
    "sessions_revoked",
    "device_name",
    "platform",
    "method",
    "signing_method",
    "label",
}


def _event_out(a: AuditLog) -> SecurityEventOut:
    return SecurityEventOut(
        id=a.id,
        action=a.action,
        ip_address=a.ip_address,
        user_agent=a.user_agent,
        details={k: v for k, v in (a.details or {}).items() if k in SAFE_DETAIL_KEYS},
        created_at=a.created_at,
    )


async def security_events(
    db: AsyncSession, user_id: uuid.UUID, limit: int, offset: int, action: str | None = None
) -> tuple[list[SecurityEventOut], int]:
    q = select(AuditLog).where(
        AuditLog.actor_user_id == user_id,
        or_(*(AuditLog.action.startswith(p) for p in USER_VISIBLE_PREFIXES)),
    )
    if action:
        q = q.where(AuditLog.action.startswith(action))
    total = await db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = await db.scalars(q.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset))
    return [_event_out(a) for a in rows], total


def _notification_out(n: Notification) -> NotificationOut:
    return NotificationOut(
        id=n.id,
        type=n.type,
        transaction_id=n.transaction_id,
        payload=n.payload or {},
        delivery_status=n.delivery_status,
        read=n.read_at is not None,
        read_at=n.read_at,
        created_at=n.created_at,
    )


async def notifications(
    db: AsyncSession, user_id: uuid.UUID, limit: int, offset: int, unread_only: bool
) -> tuple[list[NotificationOut], int, int]:
    q = select(Notification).where(Notification.user_id == user_id)
    unread = (
        await db.scalar(
            select(func.count()).where(
                Notification.user_id == user_id, Notification.read_at.is_(None)
            )
        )
        or 0
    )
    if unread_only:
        q = q.where(Notification.read_at.is_(None))
    total = await db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = await db.scalars(
        q.order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [_notification_out(n) for n in rows], total, unread


async def mark_read(
    db: AsyncSession, user_id: uuid.UUID, notification_id: uuid.UUID
) -> NotificationOut:
    n = await db.scalar(
        select(Notification).where(
            Notification.id == notification_id, Notification.user_id == user_id
        )
    )
    if n is None:
        raise not_found("Notification")
    if n.read_at is None:
        n.read_at = utcnow()
        await db.commit()
    return _notification_out(n)


async def mark_all_read(db: AsyncSession, user_id: uuid.UUID) -> int:
    res = await db.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    await db.commit()
    return res.rowcount or 0
