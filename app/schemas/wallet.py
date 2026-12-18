import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.enums import AddressVerification, WalletStatus, WalletType
from app.schemas.common import ORMModel


class AddressIn(BaseModel):
    network: str = Field(max_length=32)
    address: str = Field(min_length=20, max_length=64)


class WalletCreate(BaseModel):
    """Register public addresses. They stay unverified until ownership is proven."""

    wallet_type: WalletType
    label: str | None = Field(default=None, max_length=100)
    provider: str | None = Field(default=None, max_length=64)
    addresses: list[AddressIn] = Field(min_length=1, max_length=10)


class ConnectRequest(BaseModel):
    network: str = Field(max_length=32)
    address: str = Field(min_length=20, max_length=64)
    wallet_id: uuid.UUID | None = None  # add to an existing wallet; omit to create one on verify
    wallet_type: WalletType = WalletType.CONNECTED
    label: str | None = Field(default=None, max_length=100)
    provider: str | None = Field(default=None, max_length=64)


class ChallengeOut(BaseModel):
    challenge_id: uuid.UUID
    network: str
    address: str
    message: str  # sign exactly this text, byte for byte
    signing_method: str
    expires_at: datetime


class VerifyOwnershipRequest(BaseModel):
    challenge_id: uuid.UUID
    signature: str = Field(min_length=130, max_length=140)


class WalletAddressOut(ORMModel):
    id: uuid.UUID
    network: str
    address: str
    verification_status: AddressVerification
    verification_method: str | None
    verified_at: datetime | None


class WalletOut(ORMModel):
    id: uuid.UUID
    wallet_type: WalletType
    label: str | None
    provider: str | None
    status: WalletStatus
    created_at: datetime
    disconnected_at: datetime | None
    addresses: list[WalletAddressOut]
