import uuid
from datetime import datetime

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
