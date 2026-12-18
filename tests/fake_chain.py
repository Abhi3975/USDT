"""A controllable in-memory chain used by API tests (installed via override_adapter_factory)."""

from dataclasses import dataclass, field

from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.chains.types import BlockRef, ProviderHealth, TokenBalanceRead, TokenMetadata


@dataclass
class FakeChain:
    balances: dict[tuple[str, str, str], int] = field(default_factory=dict)  # (net, token, addr)
    decimals: dict[str, int] = field(default_factory=dict)
    metadata: dict[str, TokenMetadata] = field(default_factory=dict)
    down: set[str] = field(default_factory=set)
    head: int = 1000
    final_lag: int = 20
    reads: int = 0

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

    async def aclose(self):
        return None
