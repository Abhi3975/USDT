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

    async def observe_transaction(self, tx_hash: str) -> "TxObservation": ...

    async def nonce_used(self, address: str, nonce: int) -> bool: ...

    async def estimate_transfer(
        self, contract: str, sender: str, recipient: str, amount: int
    ) -> "FeeEstimate": ...

    async def head(self) -> BlockRef: ...

    async def block_hash_at(self, number: int) -> str | None: ...

    async def scan(
        self,
        from_block: int,
        to_block: int,
        contracts: list[str],
        watched: set[str],
        expected_parent: str | None = None,
    ) -> "ScanResult": ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class TransferLog:
    """A decoded Transfer(address,address,uint256) event. Contract and addresses are normalised."""

    log_index: int
    contract: str
    from_address: str
    to_address: str
    amount: int
    raw: dict


@dataclass
class TxObservation:
    """What the chain says about one transaction hash, read from a single provider."""

    tx_hash: str
    found: bool  # the node knows the transaction (pending or mined)
    mined: bool  # included in a block
    success: bool | None  # execution result, None until mined
    failure_reason: str | None
    sender: str | None
    nonce: int | None  # EVM only (used to detect replacement)
    block: BlockRef | None
    canonical: bool  # the block is still the chain's block at that height
    confirmations: int
    final: bool  # meets the network's finality policy
    head_block: int
    transfers: list[TransferLog]
    provider: str
    raw: dict  # compact receipt summary kept for audit


@dataclass(frozen=True)
class FeeEstimate:
    native_symbol: str
    fee_raw: int  # in the native coin's base unit (wei / sun)
    native_decimals: int
    native_balance_raw: int
    sufficient: bool
    details: dict  # gas limit and price, or energy and bandwidth


@dataclass(frozen=True)
class FoundTransfer:
    """A Transfer event found by a scan, with the block it was seen in."""

    tx_hash: str
    block_number: int
    block_hash: str
    transfer: TransferLog


@dataclass
class ScanResult:
    """What a block-range scan saw. `end` is the last block covered (the new cursor)."""

    end: BlockRef
    transfers: list[FoundTransfer]
    block_hashes: dict[int, str]  # heights whose hash the scan observed (for reorg checks)
    provider: str
