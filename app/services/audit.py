"""Write audit events. Callers must never pass secrets (passwords, tokens, signatures)."""

import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import client_ip
from app.models import AuditLog


@dataclass(frozen=True)
class RequestContext:
    ip: str | None
    user_agent: str | None

    @classmethod
    def from_request(cls, request: Request) -> "RequestContext":
        ip = client_ip(request)
        return cls(
            ip=None if ip == "unknown" else ip,
            user_agent=(request.headers.get("user-agent") or "")[:512] or None,
        )


def record(
    db: AsyncSession,
    action: str,
    ctx: RequestContext | None = None,
    actor_user_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: object | None = None,
    **details: Any,
) -> None:
    """Add an audit row to the current unit of work (committed with the caller's changes)."""
    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            ip_address=ctx.ip if ctx else None,
            user_agent=ctx.user_agent if ctx else None,
            details=details,
        )
    )
