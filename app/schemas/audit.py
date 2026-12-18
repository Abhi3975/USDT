import uuid
from datetime import datetime
from typing import Any

from app.schemas.common import IPStr, ORMModel


class AuditLogOut(ORMModel):
    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    action: str
    target_type: str | None
    target_id: str | None
    ip_address: IPStr
    user_agent: str | None
    details: dict[str, Any]
    created_at: datetime
