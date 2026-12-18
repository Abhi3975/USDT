"""TRON adapter over the java-tron HTTP API (TRC-20 reads).

"final" reads run against solidified state (/walletsolidity), "latest" against the head.

TRON's constant-call API does not report which block's state it executed against (the
ref_block in its response is only the reference block for transaction building, which trails
the head). So a read is bracketed: the (solid) head is fetched immediately before and after the
call, and the result is accepted only if both are the same block. Blocks come every 3 seconds
and a call takes a fraction of that, so retries are rare.
"""

import asyncio
from typing import Any

from app.chains.abi import (
    TRANSFER_TOPIC,
    AbiDecodeError,
    decode_string,
    decode_uint256,
    encode_address_arg,
    encode_transfer,
    topic_to_address20,
)
from app.chains.addresses import (
    InvalidAddressError,
    normalize_tron_address,
    tron_address_from_bytes20,
    tron_address_to_bytes20,
)
from app.chains.rpc import ChainCallError, Endpoint, ProviderError, ProviderPool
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

TRANSFER_TOPIC_HEX = TRANSFER_TOPIC[2:]
BANDWIDTH_PER_TRC20_TRANSFER = 345  # bytes, typical for a TRC-20 transfer transaction
SUN_PER_BANDWIDTH = 1000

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

    async def _post_any(self, ep: Endpoint, path: str, body: dict[str, Any]) -> Any:
        data = await self.pool.post_json(ep, ep.url.rstrip("/") + path, body)
        if isinstance(data, dict) and "Error" in data:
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

    # -- transactions ---------------------------------------------------------------------------

    @staticmethod
    def decode_transfers(logs: list[dict]) -> list[TransferLog]:
        """TRON logs carry no index; the position in the receipt's log list is the event index."""
        out = []
        for index, log in enumerate(logs):
            topics = log.get("topics") or []
            if len(topics) != 3 or topics[0].lower() != TRANSFER_TOPIC_HEX:
                continue
            try:
                out.append(
                    TransferLog(
                        log_index=index,
                        contract=tron_address_from_bytes20(bytes.fromhex(log["address"][-40:])),
                        from_address=tron_address_from_bytes20(topic_to_address20(topics[1])),
                        to_address=tron_address_from_bytes20(topic_to_address20(topics[2])),
                        amount=int(log.get("data") or "0", 16),
                        raw=log,
                    )
                )
            except (AbiDecodeError, InvalidAddressError, KeyError, ValueError):
                continue
        return out

    async def observe_transaction(self, tx_hash: str) -> TxObservation:
        async def read(ep: Endpoint) -> TxObservation:
            head = await self._now_block(ep, solid=False)
            info = await self._post(ep, "/wallet/gettransactioninfobyid", {"value": tx_hash})
            tx = await self._post(
                ep, "/wallet/gettransactionbyid", {"value": tx_hash, "visible": True}
            )
            sender = None
            try:
                owner = tx["raw_data"]["contract"][0]["parameter"]["value"]["owner_address"]
                sender = normalize_tron_address(owner)
            except (KeyError, IndexError, TypeError, InvalidAddressError):
                pass
            if not info or "blockNumber" not in info:
                return TxObservation(
                    tx_hash,
                    found=bool(tx),
                    mined=False,
                    success=None,
                    failure_reason=None,
                    sender=sender,
                    nonce=None,
                    block=None,
                    canonical=False,
                    confirmations=0,
                    final=False,
                    head_block=head.number,
                    transfers=[],
                    provider=ep.host,
                    raw={},
                )
            number = int(info["blockNumber"])
            header = await self._post(
                ep, "/wallet/getblock", {"id_or_num": str(number), "detail": False}
            )
            block_id = header.get("blockID")
            if not block_id:
                raise ProviderError("block header unavailable")
            solid_info = await self._post(
                ep, "/walletsolidity/gettransactioninfobyid", {"value": tx_hash}
            )
            final = int(solid_info.get("blockNumber", -1)) == number
            receipt = info.get("receipt") or {}
            outcome = receipt.get("result")  # SUCCESS / REVERT / OUT_OF_ENERGY ... (contract calls)
            failed = info.get("result") == "FAILED" or (
                outcome is not None and outcome != "SUCCESS"
            )
            reason = None
            if failed:
                msg = info.get("resMessage", "")
                try:
                    msg = bytes.fromhex(msg).decode("utf-8", "replace")
                except ValueError:
                    pass
                reason = f"{outcome or 'FAILED'}{': ' + msg if msg else ''}"[:300]
            return TxObservation(
                tx_hash,
                found=True,
                mined=True,
                success=not failed,
                failure_reason=reason,
                sender=sender,
                nonce=None,
                block=BlockRef(number, block_id, int(info.get("blockTimeStamp", 0)) // 1000),
                canonical=True,  # TRON reorgs are bounded by solidification; "final" is the guard
                confirmations=max(0, head.number - number + 1),
                final=final,
                head_block=head.number,
                transfers=[] if failed else self.decode_transfers(info.get("log") or []),
                provider=ep.host,
                raw={
                    "blockNumber": number,
                    "receipt": receipt,
                    "fee": info.get("fee"),
                    "result": info.get("result", "SUCCESS"),
                },
            )

        return await self.pool.run(read)

    async def nonce_used(self, address: str, nonce: int) -> bool:
        return False  # TRON has no account nonces; transactions expire instead

    async def estimate_transfer(
        self, contract: str, sender: str, recipient: str, amount: int
    ) -> FeeEstimate:
        param = encode_transfer(tron_address_to_bytes20(recipient), amount)[8:]  # drop selector

        async def read(ep: Endpoint) -> FeeEstimate:
            sim = await self._post(
                ep,
                "/wallet/triggerconstantcontract",
                {
                    "owner_address": sender,
                    "contract_address": contract,
                    "function_selector": "transfer(address,uint256)",
                    "parameter": param,
                    "visible": True,
                },
            )
            result = sim.get("result") or {}
            if not result.get("result"):
                msg = result.get("message", "")
                try:
                    msg = bytes.fromhex(msg).decode("utf-8", "replace")
                except ValueError:
                    pass
                raise ChainCallError(f"transfer would fail: {msg or 'unknown'}"[:200])
            energy = int(sim.get("energy_used", 0))
            params = await self._post(ep, "/wallet/getchainparameters")
            energy_fee = next(
                (
                    int(p.get("value", 0))
                    for p in params.get("chainParameter", [])
                    if p.get("key") == "getEnergyFee"
                ),
                420,
            )
            res = await self._post(
                ep, "/wallet/getaccountresource", {"address": sender, "visible": True}
            )
            account = await self._post(
                ep, "/wallet/getaccount", {"address": sender, "visible": True}
            )
            energy_left = max(0, int(res.get("EnergyLimit", 0)) - int(res.get("EnergyUsed", 0)))
            bandwidth_left = max(
                0, int(res.get("freeNetLimit", 0)) - int(res.get("freeNetUsed", 0))
            ) + max(0, int(res.get("NetLimit", 0)) - int(res.get("NetUsed", 0)))
            energy_burn = max(0, energy - energy_left) * energy_fee
            bandwidth_burn = (
                0
                if bandwidth_left >= BANDWIDTH_PER_TRC20_TRANSFER
                else BANDWIDTH_PER_TRC20_TRANSFER * SUN_PER_BANDWIDTH
            )
            fee = energy_burn + bandwidth_burn
            balance = int(account.get("balance", 0))
            return FeeEstimate(
                native_symbol="",
                fee_raw=fee,
                native_decimals=6,
                native_balance_raw=balance,
                sufficient=balance >= fee,
                details={
                    "energy_required": energy,
                    "energy_available": energy_left,
                    "energy_price_sun": energy_fee,
                    "bandwidth_available": bandwidth_left,
                    "fee_limit_sun": max(energy * energy_fee * 12 // 10, 1_000_000),
                },
            )

        return await self.pool.run(read)

    # -- scanning (listeners) ------------------------------------------------------------------

    async def head(self) -> BlockRef:
        return await self.pool.run(lambda ep: self._now_block(ep, solid=False))

    async def block_hash_at(self, number: int) -> str | None:
        async def read(ep: Endpoint) -> str | None:
            header = await self._post(
                ep, "/wallet/getblock", {"id_or_num": str(number), "detail": False}
            )
            return header.get("blockID")

        return await self.pool.run(read)

    async def scan(
        self,
        from_block: int,
        to_block: int,
        contracts: list[str],
        watched: set[str],
        expected_parent: str | None = None,
    ) -> ScanResult:
        """Walk blocks one by one: header + every receipt (`gettransactioninfobyblocknum`).

        Each block's parentHash must equal the previous block's id (the first one must equal
        `expected_parent`, the cursor's hash). The scan stops at the first break, so the result
        never spans a reorganisation; the listener then sees the cursor mismatch and rolls back.
        """
        contract_set = set(contracts)

        async def read(ep: Endpoint) -> ScanResult:
            sem = asyncio.Semaphore(4)

            async def fetch(n: int) -> tuple[dict, list]:
                async with sem:
                    header = await self._post(
                        ep, "/wallet/getblock", {"id_or_num": str(n), "detail": False}
                    )
                    infos: Any = []
                    if contract_set and watched:
                        infos = await self._post_any(
                            ep, "/wallet/gettransactioninfobyblocknum", {"num": n}
                        )
                    return header, infos if isinstance(infos, list) else []

            fetched = await asyncio.gather(*(fetch(n) for n in range(from_block, to_block + 1)))
            parent = expected_parent
            end: BlockRef | None = None
            hashes: dict[int, str] = {}
            found: list[FoundTransfer] = []
            for n, (header, infos) in zip(range(from_block, to_block + 1), fetched, strict=True):
                try:
                    raw = header["block_header"]["raw_data"]
                    block_id, parent_hash = header["blockID"], raw["parentHash"]
                    if int(raw.get("number", -1)) != n:
                        raise ProviderError(f"asked for block {n}, got {raw.get('number')}")
                    ts = int(raw["timestamp"]) // 1000
                except (KeyError, TypeError, ValueError) as exc:
                    raise ProviderError(f"block {n} not available") from exc
                if parent is not None and parent_hash != parent:
                    break  # the chain changed under us; stop before the break
                parent = block_id
                hashes[n] = block_id
                end = BlockRef(n, block_id, ts)
                for info in infos:
                    if int(info.get("blockNumber", n)) != n:
                        raise ProviderError("receipt from another block")
                    for t in self.decode_transfers(info.get("log") or []):
                        if t.contract not in contract_set:
                            continue
                        if t.from_address not in watched and t.to_address not in watched:
                            continue
                        found.append(FoundTransfer(info["id"].lower(), n, block_id, t))
            if end is None:  # the very first block doesn't extend the cursor: reorg at the cursor
                end = BlockRef(from_block - 1, expected_parent or "", 0)
            return ScanResult(end=end, transfers=found, block_hashes=hashes, provider=ep.host)

        return await self.pool.run(read)

    async def aclose(self) -> None:
        return None
