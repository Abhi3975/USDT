import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.models.enums import UserRole, UserStatus
from app.schemas.common import IPStr, ORMModel


class DeviceInfo(BaseModel):
    device_id: str = Field(min_length=8, max_length=128)
    platform: str | None = Field(default=None, max_length=32)
    device_name: str | None = Field(default=None, max_length=128)
    app_version: str | None = Field(default=None, max_length=32)


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    full_name: str | None = Field(default=None, max_length=200)

    @field_validator("password")
    @classmethod
    def _strength(cls, v: str) -> str:
        if v.isdigit() or v.isalpha() or len(set(v)) < 5:
            raise ValueError("password must mix letters and numbers or symbols")
        return v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    device: DeviceInfo | None = None


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=40, max_length=200)


class LogoutRequest(BaseModel):
    all_devices: bool = False


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    session_id: uuid.UUID


class UserOut(ORMModel):
    id: uuid.UUID
    email: str
    full_name: str | None
    role: UserRole
    status: UserStatus
    created_at: datetime
    last_login_at: datetime | None


class SessionOut(ORMModel):
    id: uuid.UUID
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    ip_address: IPStr
    user_agent: str | None
    current: bool = False
