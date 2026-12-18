"""Provider failover and adapter logic against scripted fake RPC servers (no network)."""

import json

import httpx
import pytest

from app.chains.abi import format_units
from app.chains.evm import EvmAdapter
from app.chains.rpc import (
    ChainCallError,
    ChainUnavailableError,
    Endpoint,
    ProviderPool,
)
from app.chains.tron import TronAdapter
from app.models.enums import FinalityMode

TOKEN = "0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0"
HOLDER = "0x7889A67FEB77aEf75D1bfF49Aa2FDA0Cf1140A4b"


def word(n: int) -> str:
    return "0x" + format(n, "064x")


def block(n: int, h: str = "aa") -> dict:
    return {"number": hex(n), "hash": "0x" + h * 32, "timestamp": hex(1_700_000_000 + n)}


class EvmNode:
    """Minimal scripted JSON-RPC node. Records every call."""

    def __init__(
        self,
        chain_id=11155111,
        head=1000,
        finalized=980,
        balance=250_000_000,
        decimals=6,
        mode="ok",
        finalized_supported=True,
    ):
        self.chain_id, self.head, self.finalized = chain_id, head, finalized
        self.balance, self.decimals, self.mode = balance, decimals, mode
        self.finalized_supported = finalized_supported
        self.calls: list[tuple[str, list]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.mode == "html":
            return httpx.Response(404, text="<html>Not Found</html>")
        if self.mode == "429":
            return httpx.Response(429, text="slow down")
        if self.mode == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        body = json.loads(request.content)
        method, params = body["method"], body["params"]
        self.calls.append((method, params))
        result = None
        if method == "eth_chainId":
            result = hex(self.chain_id)
        elif method == "eth_getBlockByNumber":
            tag = params[0]
            if tag == "finalized" and not self.finalized_supported:
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "error": {"code": -32602, "message": "invalid block tag"},
                    },
                )
            n = {"latest": self.head, "finalized": self.finalized}.get(tag) or int(tag, 16)
            result = block(n)
        elif method == "eth_call":
            data = params[0]["data"]
            if self.mode == "revert":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "error": {"code": 3, "message": "execution reverted"},
                    },
                )
            result = word(self.balance) if data.startswith("0x70a08231") else word(self.decimals)
        elif method == "eth_getCode":
            result = "0x6080"
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})


def evm_adapter(*nodes: EvmNode, finality=FinalityMode.FINALIZED_TAG, confirmations=12):
    by_host = {f"n{i}.test": n for i, n in enumerate(nodes)}
    transport = httpx.MockTransport(lambda req: by_host[req.url.host].handle(req))
    pool = ProviderPool(
        "ethereum-sepolia",
        [Endpoint(f"https://{h}/key-SECRET") for h in by_host],
        httpx.AsyncClient(transport=transport),
    )
    return EvmAdapter("ethereum-sepolia", 11155111, finality, confirmations, pool)


async def test_balance_pinned_to_reported_block():
    node = EvmNode(head=1000, balance=1_234_567)
    read = await evm_adapter(node).token_balance(TOKEN, HOLDER)
    assert read.block.number == 1000 and read.raw == 1_234_567 and read.decimals == 6
    calls = [p for m, p in node.calls if m == "eth_call"]
    assert calls and all(p[1] == hex(1000) for p in calls)  # never "latest": exact block


async def test_final_commitment_uses_finalized_tag():
    node = EvmNode(head=1000, finalized=936)
    read = await evm_adapter(node).token_balance(TOKEN, HOLDER, "final")
    assert read.block.number == 936


async def test_final_falls_back_to_confirmations_when_tag_unsupported():
    node = EvmNode(head=1000, finalized_supported=False)
    read = await evm_adapter(node, confirmations=12).token_balance(TOKEN, HOLDER, "final")
    assert read.block.number == 988


@pytest.mark.parametrize("bad_mode", ["html", "429", "timeout"])
async def test_failover_to_backup_provider(bad_mode):
    bad, good = EvmNode(mode=bad_mode), EvmNode(balance=42)
    adapter = evm_adapter(bad, good)
    read = await adapter.token_balance(TOKEN, HOLDER)
    assert read.raw == 42 and read.provider == "n1.test"
    primary = adapter.pool.endpoints[0]
    assert primary.failures == 1 and not primary.available  # cooled down
    assert "SECRET" not in (primary.last_error or "") and primary.host == "n0.test"


async def test_wrong_chain_endpoint_is_disabled():
    wrong, good = EvmNode(chain_id=1), EvmNode()
    adapter = evm_adapter(wrong, good)
    await adapter.token_balance(TOKEN, HOLDER)
    assert adapter.pool.endpoints[0].disabled_reason == "chain id 1, expected 11155111"
    assert not any(m == "eth_call" for m, _ in wrong.calls)  # never trusted for data


async def test_all_providers_down():
    adapter = evm_adapter(EvmNode(mode="html"), EvmNode(mode="timeout"))
    with pytest.raises(ChainUnavailableError) as exc:
        await adapter.token_balance(TOKEN, HOLDER)
    assert len(exc.value.errors) == 2


async def test_revert_is_not_retried_elsewhere():
    first, second = EvmNode(mode="revert"), EvmNode()
    with pytest.raises(ChainCallError):
        await evm_adapter(first, second).token_balance(TOKEN, HOLDER)
    assert second.calls == []


async def test_health_reports_each_provider():
    adapter = evm_adapter(EvmNode(head=1000, finalized=950), EvmNode(mode="html"))
    h = await adapter.health()
    assert (h[0].ok, h[0].head_block, h[0].final_block, h[0].chain_id_ok) == (True, 1000, 950, True)
    assert h[1].ok is False and "HTTP 404" in h[1].error


# -- TRON ----------------------------------------------------------------------------------------

NILE_TOKEN = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"


class TronNode:
    def __init__(self, heads: list[int], balance=598_151_924_263, fail_message=None):
        self.heads = list(heads)  # successive getnowblock answers
        self.balance, self.fail_message = balance, fail_message
        self.paths: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.paths.append(path)
        if path.endswith("getnowblock"):
            n = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            return httpx.Response(
                200,
                json={
                    "blockID": format(n, "016x") + "ab" * 24,
                    "block_header": {"raw_data": {"number": n, "timestamp": 1_700_000_000_000 + n}},
                },
            )
        if path.endswith("triggerconstantcontract"):
            if self.fail_message:
                return httpx.Response(
                    200,
                    json={
                        "result": {
                            "code": "CONTRACT_VALIDATE_ERROR",
                            "message": self.fail_message.encode().hex(),
                        }
                    },
                )
            sel = json.loads(request.content)["function_selector"]
            value = self.balance if sel.startswith("balanceOf") else 6
            return httpx.Response(
                200,
                json={
                    "result": {"result": True},
                    "constant_result": [format(value, "064x")],
                    "transaction": {"raw_data": {}},
                },
            )
        return httpx.Response(404)


def tron_adapter(node: TronNode) -> TronAdapter:
    pool = ProviderPool(
        "tron-nile",
        [Endpoint("https://nile.test")],
        httpx.AsyncClient(transport=httpx.MockTransport(node.handle)),
    )
    return TronAdapter("tron-nile", pool)


async def test_tron_bracketed_read():
    node = TronNode(heads=[500, 500])
    read = await tron_adapter(node).token_balance(NILE_TOKEN, NILE_TOKEN)
    assert read.block.number == 500 and format_units(read.raw, read.decimals) == "598151.924263"


async def test_tron_retries_when_a_block_lands_mid_read():
    node = TronNode(heads=[500, 501, 501, 501])
    read = await tron_adapter(node).token_balance(NILE_TOKEN, NILE_TOKEN)
    assert read.block.number == 501


async def test_tron_final_uses_solidity_api():
    node = TronNode(heads=[480])
    await tron_adapter(node).token_balance(NILE_TOKEN, NILE_TOKEN, "final")
    assert {"/walletsolidity/getnowblock", "/walletsolidity/triggerconstantcontract"} <= set(
        node.paths
    )
    assert "/wallet/triggerconstantcontract" not in node.paths


async def test_tron_contract_error_is_decoded():
    node = TronNode(heads=[500], fail_message="No contract or not a valid smart contract")
    with pytest.raises(ChainCallError, match="not a valid smart contract"):
        await tron_adapter(node).token_balance(NILE_TOKEN, NILE_TOKEN)


@pytest.mark.parametrize(
    ("raw", "decimals", "expected"),
    [
        (250_000_000, 6, "250.00"),
        (1_234_567, 6, "1.234567"),
        (1, 6, "0.000001"),
        (0, 6, "0.00"),
        (10**18, 18, "1.00"),
        (
            2**256 - 1,
            18,
            "115792089237316195423570985008687907853269984665640564039457.584007913129639935",
        ),
        (5, 0, "5"),
    ],
)
def test_format_units(raw, decimals, expected):
    assert format_units(raw, decimals) == expected
