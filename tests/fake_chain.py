"""A controllable in-memory chain used by API tests (installed via override_adapter_factory)."""

from dataclasses import dataclass, field

from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.chains.types import (
    BlockRef,
    FeeEstimate,
    ProviderHealth,
    TokenBalanceRead,
    TokenMetadata,
    TransferLog,
    TxObservation,
)


@dataclass
class FakeTx:
    """Scripted chain state for one hash. Mutate it between verify calls to simulate progress."""

    sender: str
    transfers: list[TransferLog] = field(default_factory=list)
    mined: bool = True
    found: bool = True
    success: bool = True
    block_number: int = 990
    block_hash: str = "0x" + "11" * 32
    canonical: bool = True
    final: bool = False
    nonce: int | None = 7
    failure_reason: str | None = None


def transfer(contract, frm, to, amount, index=0):
    return TransferLog(index, contract, frm, to, amount, {"fake": True})


@dataclass
class FakeChain:
    balances: dict[tuple[str, str, str], int] = field(default_factory=dict)  # (net, token, addr)
    decimals: dict[str, int] = field(default_factory=dict)
    metadata: dict[str, TokenMetadata] = field(default_factory=dict)
    down: set[str] = field(default_factory=set)
    head: int = 1000
    final_lag: int = 20
    reads: int = 0
    txs: dict[str, FakeTx] = field(default_factory=dict)
    used_nonces: dict[str, int] = field(default_factory=dict)  # sender -> next nonce
    fee: int = 2_000_000
    native: dict[str, int] = field(default_factory=dict)
    reject_transfer: str | None = None

    def adapter(self, network):
        return FakeAdapter(self, network.key)


class FakeAdapter:
    def __init__(self, chain: FakeChain, network_key: str):
        self.chain, self.network_key = chain, network_key

    def _check(self):
        if self.network_key in self.chain.down:
            raise ChainUnavailableError(self.network_key, ["fake: down"])

    async def token_balance(self, contract, address, commitment="latest"):
        self._check()
        self.chain.reads += 1
        n = self.chain.head - (self.chain.final_lag if commitment == "final" else 0)
        return TokenBalanceRead(
            raw=self.chain.balances.get((self.network_key, contract, address), 0),
            decimals=self.chain.decimals.get(contract, 6),
            block=BlockRef(n, "0x" + "ab" * 32, 1_766_000_000),
            provider="fake-rpc.test",
        )

    async def token_metadata(self, contract):
        self._check()
        if contract not in self.chain.metadata:
            raise ChainCallError("no contract deployed at this address")
        return self.chain.metadata[contract]

    async def health(self):
        ok = self.network_key not in self.chain.down
        return [
            ProviderHealth(
                "fake-rpc.test",
                ok,
                12 if ok else None,
                self.chain.head if ok else None,
                self.chain.head - self.chain.final_lag if ok else None,
                True,
                None if ok else "down",
                False,
            )
        ]

    async def observe_transaction(self, tx_hash):
        self._check()
        c = self.chain
        t = c.txs.get(tx_hash)
        if t is None:
            return TxObservation(
                tx_hash,
                False,
                False,
                None,
                None,
                None,
                None,
                None,
                False,
                0,
                False,
                c.head,
                [],
                "fake-rpc.test",
                {},
            )
        if not t.mined:
            return TxObservation(
                tx_hash,
                t.found,
                False,
                None,
                None,
                t.sender,
                t.nonce,
                None,
                False,
                0,
                False,
                c.head,
                [],
                "fake-rpc.test",
                {},
            )
        return TxObservation(
            tx_hash,
            True,
            True,
            t.success,
            None if t.success else (t.failure_reason or "execution reverted"),
            t.sender,
            t.nonce,
            BlockRef(t.block_number, t.block_hash, 1_766_000_000),
            t.canonical,
            max(0, c.head - t.block_number + 1),
            t.final and t.canonical,
            c.head,
            list(t.transfers) if t.success else [],
            "fake-rpc.test",
            {"status": t.success},
        )

    async def nonce_used(self, address, nonce):
        self._check()
        return self.chain.used_nonces.get(address, 0) > nonce

    async def estimate_transfer(self, contract, sender, recipient, amount):
        self._check()
        if self.chain.reject_transfer:
            raise ChainCallError(self.chain.reject_transfer)
        bal = self.chain.native.get(sender, 10**18)
        return FeeEstimate(
            "",
            self.chain.fee,
            18,
            bal,
            bal >= self.chain.fee,
            {"gas_limit": 60000, "gas_price_wei": 33, "fee_limit_sun": 30_000_000},
        )

    async def aclose(self):
        return None
