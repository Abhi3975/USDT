import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import forbidden, unauthorized
from app.core.security import decode_access_token, utcnow
from app.db.session import get_db
from app.models import User, UserSession
from app.models.enums import UserRole, UserStatus
from app.services.audit import RequestContext

DB = Annotated[AsyncSession, Depends(get_db)]
_bearer = HTTPBearer(auto_error=False)


@dataclass
class CurrentUser:
    user: User
    session_id: uuid.UUID

    @property
    def id(self) -> uuid.UUID:
        return self.user.id


async def get_current_user(
    db: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> CurrentUser:
    if creds is None or creds.scheme.lower() != "bearer":
        raise unauthorized()
    claims = decode_access_token(creds.credentials)
    if claims is None:
        raise unauthorized("Invalid or expired access token", code="invalid_token")
    # Check the session on every request, so logout and revocation take effect immediately.
    session = await db.scalar(select(UserSession).where(UserSession.id == claims.session_id))
    if (
        session is None
        or session.user_id != claims.user_id
        or session.revoked_at is not None
        or session.expires_at <= utcnow()
    ):
        raise unauthorized("This session has ended, sign in again", code="session_revoked")
    if session.user.status != UserStatus.ACTIVE:
        raise unauthorized("This account is disabled", code="account_disabled")
    return CurrentUser(user=session.user, session_id=session.id)


Auth = Annotated[CurrentUser, Depends(get_current_user)]


async def require_admin(current: Auth) -> CurrentUser:
    if current.user.role != UserRole.ADMIN:
        raise forbidden("Administrator access required")
    return current


Admin = Annotated[CurrentUser, Depends(require_admin)]


def request_context(request: Request) -> RequestContext:
    return RequestContext.from_request(request)


Ctx = Annotated[RequestContext, Depends(request_context)]


@dataclass
class Pagination:
    limit: int
    offset: int


def pagination(
    limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0)] = 0
) -> Pagination:
    return Pagination(limit, offset)


Paging = Annotated[Pagination, Depends(pagination)]
