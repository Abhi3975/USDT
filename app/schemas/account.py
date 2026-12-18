import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.models.enums import NotificationStatus
from app.schemas.common import IPStr, Page


class SecurityEventOut(BaseModel):
    id: uuid.UUID
    action: str
    ip_address: IPStr
    user_agent: str | None
    details: dict[str, Any]
    created_at: datetime


class NotificationOut(BaseModel):
    id: uuid.UUID
    type: str
    transaction_id: uuid.UUID | None
    payload: dict[str, Any]
    delivery_status: NotificationStatus  # push delivery; the in-app feed doesn't depend on it
    read: bool
    read_at: datetime | None
    created_at: datetime


class NotificationPage(Page[NotificationOut]):
    unread: int
