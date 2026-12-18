from fastapi import APIRouter, Request, status

from app.api.deps import DB, Auth, Ctx
from app.core.config import get_settings
from app.core.rate_limit import client_ip, enforce
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
    UserOut,
)
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(data: RegisterRequest, request: Request, db: DB, ctx: Ctx):
    s = get_settings()
    await enforce(f"register:ip:{client_ip(request)}", s.rate_limit_auth_per_window)
    return await auth_service.register(db, data, ctx)


@router.post("/login", response_model=TokenPair)
async def login(data: LoginRequest, request: Request, db: DB, ctx: Ctx):
    s = get_settings()
    await enforce(f"login:ip:{client_ip(request)}", s.rate_limit_auth_per_window)
    await enforce(
        f"login:email:{auth_service.normalize_email(str(data.email))}", s.rate_limit_auth_per_window
    )
    return await auth_service.login(db, data, ctx)


@router.post("/refresh", response_model=TokenPair)
async def refresh(data: RefreshRequest, request: Request, db: DB, ctx: Ctx):
    await enforce(f"refresh:ip:{client_ip(request)}", get_settings().rate_limit_auth_per_window * 3)
    return await auth_service.refresh(db, data.refresh_token, ctx)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(current: Auth, db: DB, ctx: Ctx, data: LogoutRequest | None = None):
    await auth_service.logout(
        db, current.id, current.session_id, bool(data and data.all_devices), ctx
    )
