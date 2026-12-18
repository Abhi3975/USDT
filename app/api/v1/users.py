import uuid

from fastapi import APIRouter, status

from app.api.deps import DB, Auth, Ctx
from app.core.errors import not_found
from app.schemas.auth import SessionOut, UserOut
from app.services import auth_service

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
