import uuid
from datetime import datetime

from fastapi import APIRouter
from sqlalchemy import func, select

from app.api.deps import DB, Admin, Paging
from app.api.v1.registry import token_out
from app.models import AuditLog
from app.schemas.audit import AuditLogOut
from app.schemas.chain import NetworkOut, TokenOut
from app.schemas.common import Page
from app.services import network_service

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/audit-logs", response_model=Page[AuditLogOut])
async def audit_logs(
    _: Admin,
    db: DB,
    paging: Paging,
    action: str | None = None,
    actor_user_id: uuid.UUID | None = None,
    since: datetime | None = None,
):
    q = select(AuditLog)
    if action:
        q = q.where(AuditLog.action.startswith(action))
    if actor_user_id:
        q = q.where(AuditLog.actor_user_id == actor_user_id)
    if since:
        q = q.where(AuditLog.created_at >= since)
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = await db.scalars(
        q.order_by(AuditLog.created_at.desc()).limit(paging.limit).offset(paging.offset)
    )
    items = [AuditLogOut.model_validate(r) for r in rows]
    return Page(items=items, total=total or 0, limit=paging.limit, offset=paging.offset)


@router.get("/networks", response_model=list[NetworkOut])
async def all_networks(_: Admin, db: DB):
    return await network_service.list_networks(db, include_disabled=True)


@router.get("/tokens", response_model=list[TokenOut])
async def all_tokens(_: Admin, db: DB):
    """Every registry entry, including disabled and not-yet-verified ones."""
    return [token_out(t) for t in await network_service.list_tokens(db, include_disabled=True)]
