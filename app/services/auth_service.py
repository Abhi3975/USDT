"""Registration, login, refresh-token rotation (with reuse detection) and logout."""

import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, unauthorized
from app.core.security import (
    create_access_token,
    format_refresh_token,
    hash_password,
    hashes_match,
    new_refresh_secret,
    parse_refresh_token,
    password_needs_rehash,
    sha256_hex,
    utcnow,
    verify_password,
)
from app.models import DeviceSession, User, UserSession
from app.models.enums import UserStatus
from app.schemas.auth import DeviceInfo, LoginRequest, RegisterRequest, TokenPair
from app.services import audit
from app.services.audit import RequestContext


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def register(db: AsyncSession, data: RegisterRequest, ctx: RequestContext) -> User:
    email = normalize_email(str(data.email))
    user = User(email=email, password_hash=hash_password(data.password), full_name=data.full_name)
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise AppError("email_taken", "An account with this email already exists", 409) from None
    audit.record(
        db, "auth.register", ctx, actor_user_id=user.id, target_type="user", target_id=user.id
    )
    await db.commit()
    return user


async def _upsert_device(
    db: AsyncSession, user: User, device: DeviceInfo | None, ctx: RequestContext
) -> DeviceSession | None:
    if device is None:
        return None
    row = await db.scalar(
        select(DeviceSession).where(
            DeviceSession.user_id == user.id, DeviceSession.device_id == device.device_id
        )
    )
    if row is None:
        row = DeviceSession(user_id=user.id, device_id=device.device_id)
        db.add(row)
    row.platform = device.platform
    row.device_name = device.device_name
    row.app_version = device.app_version
    row.last_ip = ctx.ip
    row.last_seen_at = utcnow()
    row.revoked_at = None
    await db.flush()
    return row


def _issue(user: User, session: UserSession, secret: str) -> TokenPair:
    access, ttl = create_access_token(user.id, session.id, user.role.value)
    return TokenPair(
        access_token=access,
        refresh_token=format_refresh_token(session.id, secret),
        expires_in=ttl,
        session_id=session.id,
    )


async def login(db: AsyncSession, data: LoginRequest, ctx: RequestContext) -> TokenPair:
    email = normalize_email(str(data.email))
    user = await db.scalar(select(User).where(User.email == email))
    if not verify_password(data.password, user.password_hash if user else None):
        audit.record(
            db,
            "auth.login.failure",
            ctx,
            actor_user_id=user.id if user else None,
            reason="invalid_credentials",
            email_hash=sha256_hex(email)[:16],  # correlate attempts without storing the address
        )
        await db.commit()
        raise unauthorized("Email or password is incorrect", code="invalid_credentials")
    assert user is not None
    if user.status != UserStatus.ACTIVE:
        audit.record(
            db, "auth.login.failure", ctx, actor_user_id=user.id, reason="account_disabled"
        )
        await db.commit()
        raise AppError("account_disabled", "This account is disabled", 403)

    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(data.password)

    device = await _upsert_device(db, user, data.device, ctx)
    secret = new_refresh_secret()
    session = UserSession(
        id=uuid.uuid4(),
        user_id=user.id,
        device_session_id=device.id if device else None,
        refresh_token_hash=sha256_hex(secret),
        expires_at=utcnow() + timedelta(seconds=get_settings().refresh_token_ttl_seconds),
        ip_address=ctx.ip,
        user_agent=ctx.user_agent,
    )
    db.add(session)
    user.last_login_at = utcnow()
    audit.record(
        db,
        "auth.login.success",
        ctx,
        actor_user_id=user.id,
        target_type="session",
        target_id=session.id,
    )
    await db.commit()
    return _issue(user, session, secret)


async def refresh(db: AsyncSession, refresh_token: str, ctx: RequestContext) -> TokenPair:
    parsed = parse_refresh_token(refresh_token)
    if parsed is None:
        raise unauthorized("Invalid refresh token", code="invalid_refresh_token")
    session_id, secret = parsed

    session = await db.scalar(
        select(UserSession).where(UserSession.id == session_id).with_for_update(of=UserSession)
    )
    if session is None:
        raise unauthorized("Invalid refresh token", code="invalid_refresh_token")
    if session.revoked_at is not None:
        raise unauthorized("This session has ended, sign in again", code="session_revoked")
    if session.expires_at <= utcnow():
        raise unauthorized("This session has expired, sign in again", code="session_expired")

    if not hashes_match(secret, session.refresh_token_hash):
        # A valid session id with the wrong secret means an old (already rotated) token is being
        # replayed, which suggests it was stolen. End the whole session to protect the user.
        session.revoked_at = utcnow()
        session.revoked_reason = "refresh_token_reuse"
        audit.record(
            db,
            "auth.refresh.reuse_detected",
            ctx,
            actor_user_id=session.user_id,
            target_type="session",
            target_id=session.id,
            matched_previous=hashes_match(secret, session.previous_refresh_token_hash),
        )
        await db.commit()
        raise unauthorized(
            "Refresh token reuse detected, sign in again", code="refresh_token_reused"
        )

    user = session.user
    if user.status != UserStatus.ACTIVE:
        raise AppError("account_disabled", "This account is disabled", 403)

    new_secret = new_refresh_secret()
    session.previous_refresh_token_hash = session.refresh_token_hash
    session.refresh_token_hash = sha256_hex(new_secret)
    session.rotation_count += 1
    session.last_used_at = utcnow()
    session.ip_address = ctx.ip
    await db.commit()
    return _issue(user, session, new_secret)


async def revoke_session(
    db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID, reason: str, ctx: RequestContext
) -> bool:
    result = await db.execute(
        update(UserSession)
        .where(
            UserSession.id == session_id,
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=func.now(), revoked_reason=reason)
    )
    revoked = (result.rowcount or 0) > 0  # type: ignore[attr-defined]
    if revoked:
        audit.record(
            db,
            "auth.session.revoked",
            ctx,
            actor_user_id=user_id,
            target_type="session",
            target_id=session_id,
            reason=reason,
        )
    await db.commit()
    return revoked


async def logout(
    db: AsyncSession,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    all_devices: bool,
    ctx: RequestContext,
) -> int:
    if not all_devices:
        return int(await revoke_session(db, user_id, session_id, "logout", ctx))
    result = await db.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=func.now(), revoked_reason="logout_all")
    )
    count = result.rowcount or 0  # type: ignore[attr-defined]
    audit.record(db, "auth.logout_all", ctx, actor_user_id=user_id, sessions_revoked=count)
    await db.commit()
    return count


async def list_sessions(db: AsyncSession, user_id: uuid.UUID) -> list[UserSession]:
    rows = await db.scalars(
        select(UserSession)
        .where(
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > func.now(),
        )
        .order_by(UserSession.created_at.desc())
    )
    return list(rows)
