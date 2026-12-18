import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator


class IndexerOut(BaseModel):
    network: str
    indexer: str
    last_block_number: int
    last_block_hash: str | None
    stored_block_hashes: int
    updated_at: datetime


class ReplayRequest(BaseModel):
    from_block: int = Field(ge=0)
    to_block: int = Field(ge=0)
    address: str | None = Field(default=None, max_length=64, description="Limit to one address")

    @model_validator(mode="after")
    def ordered(self):
        if self.to_block < self.from_block:
            raise ValueError("to_block must be >= from_block")
        return self


class ReplayOut(BaseModel):
    network: str
    from_block: int
    to_block: int
    transfers: int
    new_transactions: int
    verified: int
    deferred: int


class FindingOut(BaseModel):
    id: uuid.UUID
    network: str
    token_symbol: str
    token_contract: str
    address: str
    from_block: int
    to_block: int
    chain_delta_raw: str
    indexed_delta_raw: str
    kind: str
    status: str
    details: dict[str, Any] | None
    created_at: datetime
    resolved_at: datetime | None
    resolution_note: str | None


class ResolveFinding(BaseModel):
    note: str = Field(min_length=5, max_length=1000)
