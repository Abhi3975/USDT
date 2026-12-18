"""Ethereum / BNB Smart Chain adapter over plain JSON-RPC (ERC-20 / BEP-20 reads).

Every read is pinned to an explicit block number, so the reported block is exactly the state
the balance came from.
"""

from typing import Any

from app.chains.abi import (
    SEL_BALANCE_OF,
    SEL_DECIMALS,
    SEL_NAME,
    SEL_SYMBOL,
    TRANSFER_TOPIC,
    AbiDecodeError,
    decode_string,
    decode_uint256,
    encode_address_arg,
    encode_transfer,
    topic_to_address20,
)
from app.chains.addresses import InvalidAddressError, normalize_evm_address
from app.chains.rpc import (
    ChainCallError,
    Endpoint,
    ProviderError,
    ProviderPool,
    WrongChainError,
)
from app.chains.types import (
    BlockRef,
    Commitment,
    FeeEstimate,
    ProviderHealth,
    TokenBalanceRead,
    TokenMetadata,
    TransferLog,
    TxObservation,
)
from app.models.enums import FinalityMode

_REVERT_HINTS = ("revert", "invalid opcode", "out of gas")


class EvmAdapter:
    def __init__(
        self,
        network_key: str,
        chain_id: int,
        finality_mode: FinalityMode,
        confirmations: int,
        pool: ProviderPool,
    ):
        self.network_key = network_key
        self.chain_id = chain_id
        self.finality_mode = finality_mode
        self.confirmations = confirmations
        self.pool = pool
        self._decimals: dict[str, int] = {}

    # -- JSON-RPC -------------------------------------------------------------------------------

    async def _rpc(self, ep: Endpoint, method: str, params: list[Any]) -> Any:
        body = await self.pool.post_json(
            ep, ep.url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        )
        if not isinstance(body, dict):
            raise ProviderError("malformed JSON-RPC response")
        if "error" in body:
            err = body["error"] or {}
            msg = str(err.get("message", ""))[:200]
            if err.get("code") == 3 or any(h in msg.lower() for h in _REVERT_HINTS):
                raise ChainCallError(msg or "execution reverted")
            raise ProviderError(f"RPC error {err.get('code')}: {msg}")
        if "result" not in body:
            raise ProviderError("JSON-RPC response has no result")
        return body["result"]

    async def _ensure_identity(self, ep: Endpoint) -> None:
        if ep.identity_checked:
            return
        reported = int(await self._rpc(ep, "eth_chainId", []), 16)
        if reported != self.chain_id:
            raise WrongChainError(f"chain id {reported}, expected {self.chain_id}")
        ep.identity_checked = True

    async def _block(self, ep: Endpoint, tag: str) -> BlockRef:
        block = await self._rpc(ep, "eth_getBlockByNumber", [tag, False])
        if not block:
            raise ProviderError(f"block {tag} not available")
        return BlockRef(int(block["number"], 16), block["hash"], int(block["timestamp"], 16))

    async def _final_block(self, ep: Endpoint) -> BlockRef:
        if self.finality_mode == FinalityMode.FINALIZED_TAG:
            try:
                return await self._block(ep, "finalized")
            except ProviderError:
                pass  # endpoint lacks the tag: fall back to counting confirmations
        head = await self._block(ep, "latest")
        return await self._block(ep, hex(max(0, head.number - self.confirmations)))

    async def _call(self, ep: Endpoint, to: str, data: str, block: int) -> str:
        result = await self._rpc(ep, "eth_call", [{"to": to, "data": data}, hex(block)])
        if not isinstance(result, str) or result in ("0x", ""):
            raise ChainCallError("empty return data (no contract at this address?)")
        return result

    async def _read_decimals(self, ep: Endpoint, contract: str, block: int) -> int:
        if contract not in self._decimals:
            try:
                self._decimals[contract] = decode_uint256(
                    await self._call(ep, contract, SEL_DECIMALS, block)
                )
            except AbiDecodeError as exc:
                raise ChainCallError(f"decimals(): {exc}") from exc
        return self._decimals[contract]

    # -- adapter API ----------------------------------------------------------------------------

    async def token_balance(
        self, contract: str, address: str, commitment: Commitment = "latest"
    ) -> TokenBalanceRead:
        arg = encode_address_arg(bytes.fromhex(address[2:]))

        async def read(ep: Endpoint) -> TokenBalanceRead:
            await self._ensure_identity(ep)
            block = await (
                self._final_block(ep) if commitment == "final" else self._block(ep, "latest")
            )
            try:
                raw = decode_uint256(
                    await self._call(ep, contract, SEL_BALANCE_OF + arg, block.number)
                )
            except AbiDecodeError as exc:
                raise ChainCallError(f"balanceOf(): {exc}") from exc
            decimals = await self._read_decimals(ep, contract, block.number)
            return TokenBalanceRead(raw, decimals, block, ep.host)

        return await self.pool.run(read)

    async def token_metadata(self, contract: str) -> TokenMetadata:
        async def read(ep: Endpoint) -> TokenMetadata:
            await self._ensure_identity(ep)
            head = await self._block(ep, "latest")
            code = await self._rpc(ep, "eth_getCode", [contract, hex(head.number)])
            if code in ("0x", "0x0", None):
                raise ChainCallError("no contract deployed at this address")
            try:
                return TokenMetadata(
                    symbol=decode_string(await self._call(ep, contract, SEL_SYMBOL, head.number)),
                    name=decode_string(await self._call(ep, contract, SEL_NAME, head.number)),
                    decimals=decode_uint256(
                        await self._call(ep, contract, SEL_DECIMALS, head.number)
                    ),
                )
            except AbiDecodeError as exc:
                raise ChainCallError(f"not an ERC-20 token: {exc}") from exc

        return await self.pool.run(read)

    async def health(self) -> list[ProviderHealth]:
        async def probe(ep: Endpoint) -> tuple[int, int]:
            await self._ensure_identity(ep)
            head = await self._block(ep, "latest")
            final = await self._final_block(ep)
            return head.number, final.number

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
                    chain_id_ok=True
                    if ep.identity_checked
                    else (False if ep.disabled_reason else None),
                    error=None if ok else ep.last_error,
                    disabled=ep.disabled_reason is not None,
                )
            )
        return out

    # -- transactions ---------------------------------------------------------------------------

    @staticmethod
    def decode_transfers(logs: list[dict]) -> list[TransferLog]:
        """Transfer(address,address,uint256) events only (ERC-721 has 4 topics and is skipped)."""
        out = []
        for log in logs:
            topics = log.get("topics") or []
            if log.get("removed") or len(topics) != 3 or topics[0].lower() != TRANSFER_TOPIC:
                continue
            try:
                out.append(
                    TransferLog(
                        log_index=int(log["logIndex"], 16),
                        contract=normalize_evm_address(log["address"]),
                        from_address=normalize_evm_address(
                            "0x" + topic_to_address20(topics[1]).hex()
                        )
                        if int(topics[1], 16)
                        else "0x" + "0" * 40,  # mint
                        to_address=normalize_evm_address("0x" + topic_to_address20(topics[2]).hex())
                        if int(topics[2], 16)
                        else "0x" + "0" * 40,  # burn
                        amount=int(log.get("data") or "0x0", 16),
                        raw={k: log.get(k) for k in ("address", "topics", "data", "logIndex")},
                    )
                )
            except (AbiDecodeError, InvalidAddressError, KeyError, ValueError):
                continue  # malformed log: never guess
        return out

    async def observe_transaction(self, tx_hash: str) -> TxObservation:
        async def read(ep: Endpoint) -> TxObservation:
            await self._ensure_identity(ep)
            head = await self._block(ep, "latest")
            tx = await self._rpc(ep, "eth_getTransactionByHash", [tx_hash])
            receipt = await self._rpc(ep, "eth_getTransactionReceipt", [tx_hash])
            sender = normalize_evm_address(tx["from"]) if tx else None
            nonce = int(tx["nonce"], 16) if tx else None
            if not receipt or not receipt.get("blockNumber"):
                return TxObservation(
                    tx_hash,
                    found=tx is not None,
                    mined=False,
                    success=None,
                    failure_reason=None,
                    sender=sender,
                    nonce=nonce,
                    block=None,
                    canonical=False,
                    confirmations=0,
                    final=False,
                    head_block=head.number,
                    transfers=[],
                    provider=ep.host,
                    raw={},
                )
            number = int(receipt["blockNumber"], 16)
            at_height = await self._block(ep, hex(number))
            canonical = at_height.hash.lower() == receipt["blockHash"].lower()
            confirmations = max(0, head.number - number + 1)
            final = False
            if canonical:
                if self.finality_mode == FinalityMode.FINALIZED_TAG:
                    final = (await self._final_block(ep)).number >= number
                else:
                    final = confirmations >= self.confirmations
            success = receipt.get("status") == "0x1"
            return TxObservation(
                tx_hash,
                found=True,
                mined=True,
                success=success,
                failure_reason=None if success else "execution reverted (receipt status 0)",
                sender=sender or normalize_evm_address(receipt["from"]),
                nonce=nonce,
                block=BlockRef(number, receipt["blockHash"], at_height.timestamp),
                canonical=canonical,
                confirmations=confirmations,
                final=final,
                head_block=head.number,
                transfers=self.decode_transfers(receipt.get("logs") or []) if success else [],
                provider=ep.host,
                raw={
                    k: receipt.get(k)
                    for k in (
                        "status",
                        "blockNumber",
                        "blockHash",
                        "from",
                        "to",
                        "gasUsed",
                        "effectiveGasPrice",
                        "transactionIndex",
                    )
                },
            )

        return await self.pool.run(read)

    async def nonce_used(self, address: str, nonce: int) -> bool:
        async def read(ep: Endpoint) -> bool:
            await self._ensure_identity(ep)
            return (
                int(await self._rpc(ep, "eth_getTransactionCount", [address, "latest"]), 16) > nonce
            )

        return await self.pool.run(read)

    async def estimate_transfer(
        self, contract: str, sender: str, recipient: str, amount: int
    ) -> FeeEstimate:
        data = "0x" + encode_transfer(bytes.fromhex(recipient[2:]), amount)

        async def read(ep: Endpoint) -> FeeEstimate:
            await self._ensure_identity(ep)
            gas = int(
                await self._rpc(
                    ep, "eth_estimateGas", [{"from": sender, "to": contract, "data": data}]
                ),
                16,
            )
            gas_price = int(await self._rpc(ep, "eth_gasPrice", []), 16)
            balance = int(await self._rpc(ep, "eth_getBalance", [sender, "latest"]), 16)
            gas_limit = gas * 12 // 10  # 20 % headroom
            fee = gas_limit * gas_price
            return FeeEstimate(
                native_symbol="",
                fee_raw=fee,
                native_decimals=18,
                native_balance_raw=balance,
                sufficient=balance >= fee,
                details={"gas_estimate": gas, "gas_limit": gas_limit, "gas_price_wei": gas_price},
            )

        return await self.pool.run(read)

    async def aclose(self) -> None:
        return None
