"""Independent chain readers for the acceptance suite.

Everything here talks to public RPC endpoints directly, never through the backend's adapters, so
the suite can check the backend's answers against the chain instead of against itself.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

from app.chains.addresses import tron_address_from_bytes20, tron_address_to_bytes20

TRANSFER = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


@dataclass
class Transfer:
    tx_hash: str
    block: int
    sender: str
    recipient: str
    amount_raw: int
    contract: str


@dataclass
class FailedTx:
    tx_hash: str
    block: int
    sender: str
    reason: str


class EvmProbe:
    family = "evm"

    def __init__(self, network: str, token: str, rpcs: list[str]):
        self.network, self.token, self.rpcs = network, token, rpcs

    async def call(self, method: str, params: list, rpc: str | None = None):
        last = None
        for url in [rpc] if rpc else self.rpcs:
            try:
                async with httpx.AsyncClient(timeout=20) as c:
                    body = (
                        await c.post(
                            url,
                            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                        )
                    ).json()
                if "error" in body:
                    raise RuntimeError(body["error"])
                return body["result"]
            except Exception as exc:  # try the next public endpoint
                last = exc
        raise RuntimeError(f"{method} failed on every endpoint: {last}")

    async def head(self) -> int:
        return int(await self.call("eth_blockNumber", []), 16)

    async def balance(self, holder: str, block: int | None = None) -> int:
        data = "0x70a08231" + holder[2:].lower().rjust(64, "0")
        tag = hex(block) if block is not None else "latest"
        return int(await self.call("eth_call", [{"to": self.token, "data": data}, tag]), 16)

    def _transfer(self, log: dict) -> Transfer:
        return Transfer(
            tx_hash=log["transactionHash"].lower(),
            block=int(log["blockNumber"], 16),
            sender="0x" + log["topics"][1][-40:],
            recipient="0x" + log["topics"][2][-40:],
            amount_raw=int(log["data"], 16),
            contract=log["address"],
        )

    async def token_transfers(self, span: int = 5000, step: int = 1000) -> list[Transfer]:
        """Recent Transfer events of the approved token, oldest first."""
        head = await self.head()
        out: list[Transfer] = []
        for start in range(head - span, head, step):
            logs = await self.call(
                "eth_getLogs",
                [
                    {
                        "address": self.token,
                        "fromBlock": hex(start),
                        "toBlock": hex(min(start + step - 1, head)),
                        "topics": ["0x" + TRANSFER],
                    }
                ],
            )
            out += [self._transfer(lg) for lg in logs if len(lg["topics"]) == 3]
        return out

    async def other_token_transfer(self) -> Transfer:
        """A real Transfer event of a contract that is NOT on the allowlist."""
        head = await self.head()
        for start in range(head - 200, head - 2000, -50):
            logs = await self.call(
                "eth_getLogs",
                [
                    {
                        "fromBlock": hex(start - 49),
                        "toBlock": hex(start),
                        "topics": ["0x" + TRANSFER],
                    }
                ],
            )
            for lg in logs:
                if (
                    len(lg["topics"]) == 3
                    and lg["address"].lower() != self.token.lower()
                    and lg["data"] not in ("0x", "")
                ):
                    return self._transfer(lg)
        raise AssertionError("no unapproved-token transfer found")

    async def failed_tx(self) -> FailedTx:
        """A real reverted transaction from a recent finalized-ish block."""
        head = await self.head()
        for block in range(head - 100, head - 400, -1):
            receipts = await self.call("eth_getBlockReceipts", [hex(block)])
            for r in receipts or []:
                if r.get("status") == "0x0":
                    return FailedTx(r["transactionHash"].lower(), block, r["from"], "reverted")
        raise AssertionError("no reverted transaction found")


class TronProbe:
    family = "tron"

    def __init__(self, network: str, token: str, base: str):
        self.network, self.token, self.base = network, token, base.rstrip("/")

    async def post(self, path: str, body: dict):
        for attempt in range(4):
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.post(f"{self.base}{path}", json=body)
            if r.status_code == 429:  # public TronGrid rate limit
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError("TronGrid kept rate limiting")

    async def head(self) -> int:
        return (await self.post("/wallet/getnowblock", {}))["block_header"]["raw_data"]["number"]

    async def solid_head(self) -> int:
        return (await self.post("/walletsolidity/getnowblock", {}))["block_header"]["raw_data"][
            "number"
        ]

    async def balance(self, holder: str, block: int | None = None) -> int:
        param = tron_address_to_bytes20(holder).hex().rjust(64, "0")
        r = await self.post(
            "/wallet/triggerconstantcontract",
            {
                "owner_address": holder,
                "contract_address": self.token,
                "function_selector": "balanceOf(address)",
                "parameter": param,
                "visible": True,
            },
        )
        return int(r["constant_result"][0], 16)

    async def token_transfers(self, limit: int = 50) -> list[Transfer]:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(
                f"{self.base}/v1/contracts/{self.token}/events",
                params={"event_name": "Transfer", "limit": limit, "only_confirmed": "true"},
            )
        out = []
        for ev in r.json()["data"]:
            res = ev["result"]
            out.append(
                Transfer(
                    tx_hash=ev["transaction_id"],
                    block=ev["block_number"],
                    sender=tron_address_from_bytes20(bytes.fromhex(res["from"][-40:])),
                    recipient=tron_address_from_bytes20(bytes.fromhex(res["to"][-40:])),
                    amount_raw=int(res["value"]),
                    contract=self.token,
                )
            )
        return sorted(out, key=lambda t: t.block)

    async def _infos(self, block: int) -> list[dict]:
        return await self.post("/wallet/gettransactioninfobyblocknum", {"num": block}) or []

    # Other TRC-20 contracts active on Nile, tried first through the events API (fast). The block
    # scan below is the fallback when none of them moved recently.
    OTHER_TRC20 = ["TKAu4PyD2fiH5m1ux8C19Dgy33N9fjvUDT", "TF17BgPaZYbz8oxbjhriubPDsA7ArKoLX3"]

    async def other_token_transfer(self) -> Transfer:
        for contract in self.OTHER_TRC20:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.get(
                    f"{self.base}/v1/contracts/{contract}/events",
                    params={"event_name": "Transfer", "limit": 20, "only_confirmed": "true"},
                )
            for ev in (r.json().get("data") or []) if r.status_code == 200 else []:
                res = ev["result"]
                if int(res.get("value", 0)) > 0:
                    return Transfer(
                        tx_hash=ev["transaction_id"],
                        block=ev["block_number"],
                        sender=tron_address_from_bytes20(bytes.fromhex(res["from"][-40:])),
                        recipient=tron_address_from_bytes20(bytes.fromhex(res["to"][-40:])),
                        amount_raw=int(res["value"]),
                        contract=contract,
                    )
        token_hex = tron_address_to_bytes20(self.token).hex()
        solid = await self.solid_head()
        for block in range(solid - 5, solid - 1200, -1):
            for info in await self._infos(block):
                for lg in info.get("log", []):
                    t = lg.get("topics", [])
                    if (
                        len(t) == 3
                        and t[0] == TRANSFER
                        and lg["address"][-40:] != token_hex
                        and lg.get("data")
                    ):
                        return Transfer(
                            tx_hash=info["id"],
                            block=block,
                            sender=tron_address_from_bytes20(bytes.fromhex(t[1][-40:])),
                            recipient=tron_address_from_bytes20(bytes.fromhex(t[2][-40:])),
                            amount_raw=int(lg["data"], 16),
                            contract=tron_address_from_bytes20(bytes.fromhex(lg["address"][-40:])),
                        )
        raise AssertionError("no unapproved-token transfer found")

    async def failed_tx(self) -> FailedTx:
        solid = await self.solid_head()
        for block in range(solid - 5, solid - 400, -1):
            for info in await self._infos(block):
                result = info.get("receipt", {}).get("result")
                if info.get("result") == "FAILED" or (result and result != "SUCCESS"):
                    tx = await self.post(
                        "/wallet/gettransactionbyid", {"value": info["id"], "visible": True}
                    )
                    owner = tx["raw_data"]["contract"][0]["parameter"]["value"]["owner_address"]
                    return FailedTx(info["id"], block, owner, result or "FAILED")
        raise AssertionError("no failed transaction found")


SEP_USDT = "0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0"
NILE_USDT = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"

PROBES = {
    # Deliberately not the backend's primary endpoint where an alternative exists.
    "ethereum-sepolia": lambda: EvmProbe(
        "ethereum-sepolia",
        SEP_USDT,
        ["https://sepolia.drpc.org", "https://ethereum-sepolia-rpc.publicnode.com"],
    ),
    "tron-nile": lambda: TronProbe("tron-nile", NILE_USDT, "https://nile.trongrid.io"),
}
