import uuid

from fastapi import APIRouter

from app.api.deps import DB, Auth, Paging
from app.schemas.account import NotificationOut, NotificationPage
from app.services import account_service

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationPage)
async def list_notifications(current: Auth, db: DB, paging: Paging, unread_only: bool = False):
    """Transaction status changes (confirmed, finalized, failed, dropped, replaced), newest
    first."""
    items, total, unread = await account_service.notifications(
        db, current.id, paging.limit, paging.offset, unread_only
    )
    return NotificationPage(
        items=items, total=total, limit=paging.limit, offset=paging.offset, unread=unread
    )


@router.post("/{notification_id}/read", response_model=NotificationOut)
async def mark_read(notification_id: uuid.UUID, current: Auth, db: DB):
    return await account_service.mark_read(db, current.id, notification_id)


@router.post("/read-all")
async def mark_all_read(current: Auth, db: DB) -> dict[str, int]:
    return {"marked": await account_service.mark_all_read(db, current.id)}
