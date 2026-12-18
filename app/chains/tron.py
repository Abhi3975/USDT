"""TRON adapter over the java-tron HTTP API (TRC-20 reads).

"final" reads run against solidified state (/walletsolidity), "latest" against the head.

TRON's constant-call API does not report which block's state it executed against (the
ref_block in its response is only the reference block for transaction building, which trails
the head). So a read is bracketed: the (solid) head is fetched immediately before and after the
call, and the result is accepted only if both are the same block. Blocks come every 3 seconds
and a call takes a fraction of that, so retries are rare.
"""

from typing import Any

from app.chains.abi import (
    AbiDecodeError,
    decode_string,
    decode_uint256,
    encode_address_arg,
)
from app.chains.addresses import tron_address_to_bytes20
from app.chains.rpc import ChainCallError, Endpoint, ProviderError, ProviderPool
from app.chains.types import BlockRef, Commitment, ProviderHealth, TokenBalanceRead, TokenMetadata

# Read-only calls need some caller address; this is TRON's well-known all-zero (burn) address.
READ_CALLER = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"


class TronAdapter:
    def __init__(self, network_key: str, pool: ProviderPool):
        self.network_key = network_key
        self.pool = pool
        self._decimals: dict[str, int] = {}

    async def _post(self, ep: Endpoint, path: str, body: dict[str, Any] | None = None) -> dict:
        data = await self.pool.post_json(ep, ep.url.rstrip("/") + path, body or {})
        if not isinstance(data, dict):
            raise ProviderError("malformed response")
        if "Error" in data:
            raise ProviderError(str(data["Error"])[:200])
        return data

    async def _now_block(self, ep: Endpoint, solid: bool) -> BlockRef:
        data = await self._post(
            ep, "/walletsolidity/getnowblock" if solid else "/wallet/getnowblock"
        )
        try:
            raw = data["block_header"]["raw_data"]
            return BlockRef(int(raw["number"]), data["blockID"], int(raw["timestamp"]) // 1000)
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("unexpected block format") from exc

    async def _trigger(
        self, ep: Endpoint, contract: str, selector: str, parameter: str = "", solid: bool = False
    ) -> tuple[str, dict]:
        body = {
            "owner_address": READ_CALLER,
            "contract_address": contract,
            "function_selector": selector,
            "visible": True,
        }
        if parameter:
            body["parameter"] = parameter
        path = (
            "/walletsolidity/triggerconstantcontract"
            if solid
            else "/wallet/triggerconstantcontract"
        )
        data = await self._post(ep, path, body)
        result = data.get("result") or {}
        if not result.get("result"):
            message = result.get("message", "")
            try:
                message = bytes.fromhex(message).decode("utf-8", "replace")
            except ValueError:
                pass
            raise ChainCallError(f"contract call failed: {message or 'unknown error'}"[:200])
        constant = data.get("constant_result") or []
        if not constant or not constant[0]:
            raise ChainCallError("empty return data")
        return constant[0], (data.get("transaction") or {}).get("raw_data") or {}

    BRACKET_ATTEMPTS = 3

    async def token_balance(
        self, contract: str, address: str, commitment: Commitment = "latest"
    ) -> TokenBalanceRead:
        solid = commitment == "final"
        param = encode_address_arg(tron_address_to_bytes20(address))

        async def read(ep: Endpoint) -> TokenBalanceRead:
            for _ in range(self.BRACKET_ATTEMPTS):
                before = await self._now_block(ep, solid)
                result, _tx = await self._trigger(ep, contract, "balanceOf(address)", param, solid)
                after = await self._now_block(ep, solid)
                if before.hash == after.hash:
                    block = before
                    break
            else:
                raise ProviderError("chain kept advancing during the read; could not pin a block")
            try:
                raw = decode_uint256(result)
            except AbiDecodeError as exc:
                raise ChainCallError(f"balanceOf(): {exc}") from exc
            if contract not in self._decimals:
                dec, _ = await self._trigger(ep, contract, "decimals()", solid=solid)
                self._decimals[contract] = decode_uint256(dec)
            return TokenBalanceRead(raw, self._decimals[contract], block, ep.host)

        return await self.pool.run(read)

    async def token_metadata(self, contract: str) -> TokenMetadata:
        async def read(ep: Endpoint) -> TokenMetadata:
            info = await self._post(ep, "/wallet/getcontract", {"value": contract, "visible": True})
            if not info.get("contract_address") and not info.get("bytecode"):
                raise ChainCallError("no contract deployed at this address")
            try:
                return TokenMetadata(
                    symbol=decode_string((await self._trigger(ep, contract, "symbol()"))[0]),
                    name=decode_string((await self._trigger(ep, contract, "name()"))[0]),
                    decimals=decode_uint256((await self._trigger(ep, contract, "decimals()"))[0]),
                )
            except AbiDecodeError as exc:
                raise ChainCallError(f"not a TRC-20 token: {exc}") from exc

        return await self.pool.run(read)

    async def health(self) -> list[ProviderHealth]:
        async def probe(ep: Endpoint) -> tuple[int, int]:
            head = await self._now_block(ep, solid=False)
            solid = await self._now_block(ep, solid=True)
            return head.number, solid.number

        out = []
        for ep, res in await self.pool.each(probe):
            ok = not isinstance(res, Exception)
            out.append(
                ProviderHealth(
                    host=ep.host,
                    ok=ok,
                    latency_ms=ep.last_latency_ms if ok else None,
                    head_block=res[0] if ok else None,
                    final_block=res[1] if ok else None,
                    chain_id_ok=None,  # TRON has no chain id; endpoints are pinned by configuration
                    error=None if ok else ep.last_error,
                    disabled=ep.disabled_reason is not None,
                )
            )
        return out

    async def aclose(self) -> None:
        return None
