import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import DB, Auth, Ctx, Paging
from app.core.errors import not_found
from app.schemas.account import SecurityEventOut
from app.schemas.auth import SessionOut, UserOut
from app.schemas.common import Page
from app.services import account_service, auth_service

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserOut)
async def me(current: Auth):
    return current.user


@router.get("/me/sessions", response_model=list[SessionOut])
async def my_sessions(current: Auth, db: DB):
    sessions = await auth_service.list_sessions(db, current.id)
    out = []
    for s in sessions:
        item = SessionOut.model_validate(s)
        item.current = s.id == current.session_id
        out.append(item)
    return out


@router.delete("/me/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_my_session(session_id: uuid.UUID, current: Auth, db: DB, ctx: Ctx):
    if not await auth_service.revoke_session(db, current.id, session_id, "user_revoked", ctx):
        raise not_found("Session")


@router.get("/me/security-events", response_model=Page[SecurityEventOut])
async def my_security_events(
    current: Auth,
    db: DB,
    paging: Paging,
    action: Annotated[
        str | None, Query(max_length=64, description="Prefix, e.g. auth.login")
    ] = None,
):
    """Your login history and other security events (logins, failed logins, sessions, wallet
    ownership proofs and disconnections), newest first."""
    items, total = await account_service.security_events(
        db, current.id, paging.limit, paging.offset, action
    )
    return Page(items=items, total=total, limit=paging.limit, offset=paging.offset)
