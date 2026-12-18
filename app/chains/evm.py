"""Ethereum / BNB Smart Chain adapter over plain JSON-RPC (ERC-20 / BEP-20 reads).

Every read is pinned to an explicit block number, so the reported block is exactly the state
the balance came from.
"""

import re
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
    FoundTransfer,
    ProviderHealth,
    ScanResult,
    TokenBalanceRead,
    TokenMetadata,
    TransferLog,
    TxObservation,
)
from app.core.config import get_settings
from app.models.enums import FinalityMode

# Provider messages that mean "query too wide" rather than "provider broken".
_RANGE_REFUSAL = re.compile(
    r"block range|range|too many|more than|exceed|span|limit|10000 results", re.IGNORECASE
)
_RANGE_HINT = re.compile(r"(\d+)\s*blocks", re.IGNORECASE)
TOPIC_OR_CHUNK = 100  # addresses per topic OR-list
ALL_LOGS_THRESHOLD = 300  # above this many watched addresses, fetch all token logs and filter
SCAN_ATTEMPTS = 3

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

    # -- scanning (listeners) ------------------------------------------------------------------

    async def head(self) -> BlockRef:
        async def read(ep: Endpoint) -> BlockRef:
            await self._ensure_identity(ep)
            return await self._block(ep, "latest")

        return await self.pool.run(read)

    async def block_hash_at(self, number: int) -> str | None:
        async def read(ep: Endpoint) -> str | None:
            await self._ensure_identity(ep)
            block = await self._rpc(ep, "eth_getBlockByNumber", [hex(number), False])
            return block["hash"] if block else None

        return await self.pool.run(read)

    async def _get_logs(
        self, ep: Endpoint, start: int, end: int, contracts: list[str], topics: list
    ) -> list[dict]:
        span = ep.log_range or get_settings().evm_log_range
        out: list[dict] = []
        cur = start
        while cur <= end:
            stop = min(end, cur + span - 1)
            try:
                logs = await self._rpc(
                    ep,
                    "eth_getLogs",
                    [
                        {
                            "address": contracts,
                            "fromBlock": hex(cur),
                            "toBlock": hex(stop),
                            "topics": topics,
                        }
                    ],
                )
            except ProviderError as exc:
                msg = str(exc)
                if span > 1 and _RANGE_REFUSAL.search(msg) and "rate" not in msg.lower():
                    hint = _RANGE_HINT.search(msg)
                    span = min(span // 2, int(hint.group(1))) if hint else span // 2
                    span = max(span, 1)
                    ep.log_range = span
                    continue
                raise
            if not isinstance(logs, list):
                raise ProviderError("eth_getLogs returned no list")
            out.extend(logs)
            cur = stop + 1
        return out

    async def scan(
        self,
        from_block: int,
        to_block: int,
        contracts: list[str],
        watched: set[str],
        expected_parent: str | None = None,
    ) -> ScanResult:
        """Approved-token Transfer logs touching `watched` in [from_block, to_block].

        The end block's hash is read before and after the log queries: if it changed, the range
        was reorganised mid-scan and the read is retried, so a result always describes one chain.
        """
        contract_set = set(contracts)

        async def read(ep: Endpoint) -> ScanResult:
            await self._ensure_identity(ep)
            for _ in range(SCAN_ATTEMPTS):
                end_before = await self._block(ep, hex(to_block))
                raw: list[dict] = []
                if contracts and watched:
                    padded = sorted("0x" + "0" * 24 + a[2:].lower() for a in watched)
                    if len(padded) > ALL_LOGS_THRESHOLD:
                        topic_sets: list[list] = [[TRANSFER_TOPIC]]
                    else:
                        topic_sets = []
                        for i in range(0, len(padded), TOPIC_OR_CHUNK):
                            chunk = padded[i : i + TOPIC_OR_CHUNK]
                            topic_sets += [[TRANSFER_TOPIC, chunk], [TRANSFER_TOPIC, None, chunk]]
                    for topics in topic_sets:
                        raw += await self._get_logs(ep, from_block, to_block, contracts, topics)
                end_after = await self._block(ep, hex(to_block))
                if end_after.hash == end_before.hash:
                    break
            else:
                raise ProviderError("chain kept reorganising during the scan")

            seen: set[tuple[str, int]] = set()
            found: list[FoundTransfer] = []
            hashes = {to_block: end_after.hash}
            for log in raw:
                for t in self.decode_transfers([log]):
                    key = (log["transactionHash"].lower(), t.log_index)
                    if key in seen or t.contract not in contract_set:
                        continue
                    if t.from_address not in watched and t.to_address not in watched:
                        continue
                    seen.add(key)
                    number = int(log["blockNumber"], 16)
                    hashes[number] = log["blockHash"]
                    found.append(FoundTransfer(key[0], number, log["blockHash"], t))
            found.sort(key=lambda f: (f.block_number, f.transfer.log_index))
            return ScanResult(end=end_after, transfers=found, block_hashes=hashes, provider=ep.host)

        return await self.pool.run(read)

    async def aclose(self) -> None:
        return None
