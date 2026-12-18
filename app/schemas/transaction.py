import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.enums import TokenClassification, TxStatus
from app.schemas.common import Page


class PrepareRequest(BaseModel):
    network: str = Field(max_length=32)
    wallet_id: uuid.UUID
    token_contract: str = Field(min_length=20, max_length=64)
    to_address: str = Field(min_length=20, max_length=64)
    amount: str = Field(
        min_length=1,
        max_length=90,
        pattern=r"^(0|[1-9][0-9]*)(\.[0-9]+)?$",
        description='Decimal string, e.g. "12.5". Never a float.',
    )


class SubmitRequest(BaseModel):
    network: str = Field(max_length=32)
    wallet_id: uuid.UUID
    transaction_hash: str = Field(min_length=64, max_length=66)
    intent_id: uuid.UUID | None = Field(default=None, description="The id returned by /prepare")


class VerifyRequest(BaseModel):
    network: str = Field(max_length=32)
    transaction_hash: str = Field(min_length=64, max_length=66)


class TokenRef(BaseModel):
    symbol: str
    contract: str
    decimals: int
    classification: TokenClassification
    issuer: str


class FeeOut(BaseModel):
    symbol: str
    fee_raw: str
    fee: str
    native_balance: str
    sufficient: bool
    details: dict[str, Any]


class PrepareOut(BaseModel):
    intent_id: uuid.UUID
    expires_at: datetime
    network: str
    chain_id: int | None
    token: TokenRef
    from_address: str
    to_address: str
    amount: str
    amount_raw: str
    token_balance: str
    token_balance_block: int
    fee: FeeOut
    unsigned_transaction: dict[str, Any]  # for the user's wallet to review, sign and broadcast
    warnings: list[str]
    note: str = "Sign and broadcast this in the user's wallet. The backend never signs."


class EventOut(BaseModel):
    log_index: int
    contract: str
    from_address: str
    to_address: str
    amount_raw: str
    amount: str
    block_number: int
    removed: bool


class HistoryOut(BaseModel):
    from_status: TxStatus | None
    to_status: TxStatus
    reason: str | None
    block_number: int | None
    confirmations: int | None
    at: datetime


class TransactionOut(BaseModel):
    id: uuid.UUID
    network: str
    tx_hash: str | None
    status: TxStatus
    direction: Literal["outgoing", "incoming", "self", "other"] | None
    token: TokenRef | None
    from_address: str | None
    to_address: str | None
    amount_raw: str | None
    amount: str | None
    block_number: int | None
    block_hash: str | None
    block_time: datetime | None
    confirmations: int
    finality: str
    finality_mode: str
    confirmations_required: int  # fallback depth; finalized-tag / solidified networks may differ
    is_final: bool  # the status can no longer change
    failure_reason: str | None
    explorer_url: str | None
    expected: dict[str, Any] | None
    submitted_at: datetime | None
    last_checked_at: datetime | None
    finalized_at: datetime | None
    created_at: datetime
    verification_deferred: bool = False
    events: list[EventOut] | None = None
    history: list[HistoryOut] | None = None


class TransactionPage(Page[TransactionOut]):
    next_cursor: str | None = None  # pass as ?cursor= for the next page (stable under inserts)


class ChainLookupOut(BaseModel):
    """A live, read-only view of a hash that is not (or not visibly) recorded for you."""

    network: str
    tx_hash: str
    found: bool
    mined: bool
    success: bool | None
    failure_reason: str | None
    block_number: int | None
    confirmations: int
    final: bool
    approved_transfers: list[EventOut]
    other_transfer_events: int
    source: Literal["blockchain"] = "blockchain"
