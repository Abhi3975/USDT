from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

Commitment = Literal["latest", "final"]


@dataclass(frozen=True)
class BlockRef:
    number: int
    hash: str
    timestamp: int  # unix seconds

    @property
    def time(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp, UTC)


@dataclass(frozen=True)
class TokenBalanceRead:
    raw: int  # base units, straight from balanceOf
    decimals: int  # read from the contract at the same block
    block: BlockRef
    provider: str  # host only


@dataclass(frozen=True)
class TokenMetadata:
    symbol: str
    name: str
    decimals: int


@dataclass
class ProviderHealth:
    host: str
    ok: bool
    latency_ms: int | None
    head_block: int | None
    final_block: int | None
    chain_id_ok: bool | None
    error: str | None
    disabled: bool


class ChainAdapter(Protocol):
    network_key: str

    async def token_balance(
        self, contract: str, address: str, commitment: Commitment = "latest"
    ) -> TokenBalanceRead: ...

    async def token_metadata(self, contract: str) -> TokenMetadata: ...

    async def health(self) -> list[ProviderHealth]: ...

    async def aclose(self) -> None: ...
