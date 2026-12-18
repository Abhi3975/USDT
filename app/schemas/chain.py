import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.enums import ChainFamily, FinalityMode, TokenClassification
from app.schemas.common import ORMModel


class NetworkOut(ORMModel):
    key: str
    name: str
    family: ChainFamily
    chain_id: int | None
    is_testnet: bool
    native_symbol: str
    address_format: str
    finality_mode: FinalityMode
    confirmations_required: int
    explorer_url: str | None


class TokenOut(ORMModel):
    id: uuid.UUID
    network: str
    contract_address: str
    symbol: str
    name: str
    decimals: int
    classification: TokenClassification
    issuer: str
    verification_source: str | None
    verified_at: datetime | None
    enabled: bool
    notes: str | None


class TokenCreate(BaseModel):
    """Add a registry entry. Symbol, name and decimals are read from the contract itself."""

    network: str = Field(max_length=32)
    contract_address: str = Field(min_length=20, max_length=64)
    classification: TokenClassification
    issuer: str = Field(min_length=2, max_length=100)
    name: str | None = Field(
        default=None, max_length=64, description="Display name; on-chain name if omitted"
    )
    notes: str | None = Field(default=None, max_length=1000)


class TokenVerify(BaseModel):
    verification_source: str = Field(
        min_length=10,
        max_length=500,
        description="Where the address was checked: issuer's official page, explorer URLs",
    )
    expected_decimals: int = Field(ge=0, le=36, description="Decimals stated by the issuer")


class ProviderStatus(BaseModel):
    host: str
    ok: bool
    latency_ms: int | None
    head_block: int | None
    final_block: int | None
    chain_id_ok: bool | None
    lagging: bool
    disabled: bool
    error: str | None


class IndexerHealth(BaseModel):
    status: str  # ok / lagging / stalled / not_running
    cursor_block: int | None
    lag_blocks: int | None
    lag_seconds: float | None  # estimated from the network's typical block time
    last_seen_at: datetime | None  # listener heartbeat
    last_error: str | None = None  # admin view only


class NetworkHealth(BaseModel):
    network: str
    status: str  # ok / degraded / down / disabled
    head_block: int | None
    final_block: int | None
    finality_lag_blocks: int | None
    providers_ok: int
    providers_total: int
    checked_at: datetime
    providers: list[ProviderStatus] | None = None  # admin view only
    indexer: IndexerHealth | None = None
