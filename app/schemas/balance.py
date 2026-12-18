from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.models.enums import TokenClassification


class BalanceOut(BaseModel):
    network: str
    chain_id: int | None
    token_symbol: str
    token_name: str
    token_contract: str
    token_classification: TokenClassification
    token_issuer: str
    wallet_address: str
    balance_raw: str  # integer base units, as a string so no client loses precision
    decimals: int
    balance: str  # formatted with integer arithmetic, never floating point
    block_number: int
    block_hash: str
    block_time: datetime
    commitment: Literal["latest", "final"]
    source: Literal["blockchain"] = "blockchain"
    provider: str
    fetched_at: datetime
    cached: bool


class AddressBalancesOut(BaseModel):
    network: str
    address: str
    verification_status: str | None = None
    balances: list[BalanceOut]
    error: dict | None = None  # set when this network could not be read; others still return


class WalletBalancesOut(BaseModel):
    wallet_id: str
    addresses: list[AddressBalancesOut]
