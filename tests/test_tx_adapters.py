"""Adapter-level transaction reads against scripted nodes, using payload shapes captured live."""

import json

import httpx

from app.chains.abi import TRANSFER_TOPIC
from app.chains.evm import EvmAdapter
from app.chains.rpc import Endpoint, ProviderPool
from app.chains.tron import TronAdapter
from app.models.enums import FinalityMode

TOKEN = "0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0"
A = "0xdae72093a77f38c6b98a4dcc89115a06941896b8"
B = "0xe20534a32f9162488a90026f268a74fbe28d272d"
TX = "0x35d12444388d2d7b775ef18cd2f16012beb096456a5a86440bb21ee54b741860"
BH = "0x23b84c8652feffe94ef12b1179e43fd38a50fea3dd40bc2f709be82feeb0ce27"


def t(addr: str) -> str:
    return "0x" + addr[2:].rjust(64, "0")


def erc20_log(i, frm, to, amount, address=TOKEN, removed=False):
    return {
        "address": address.lower(),
        "topics": [TRANSFER_TOPIC, t(frm), t(to)],
        "data": "0x" + format(amount, "064x"),
        "logIndex": hex(i),
        "removed": removed,
    }


class EvmTxNode:
    def __init__(
        self,
        receipt=None,
        tx=True,
        canonical_hash=BH,
        head=12364907,
        finalized=12364800,
        nonce_count=0,
    ):
        self.receipt, self.tx, self.canonical_hash = receipt, tx, canonical_hash
        self.head, self.finalized, self.nonce_count = head, finalized, nonce_count
        self.calls = []

    def handle(self, request):
        body = json.loads(request.content)
        m, p = body["method"], body["params"]
        self.calls.append(m)
        r = None
        if m == "eth_chainId":
            r = hex(11155111)
        elif m == "eth_getBlockByNumber":
            tag = p[0]
            n = {"latest": self.head, "finalized": self.finalized}.get(tag) or int(tag, 16)
            h = self.canonical_hash if tag not in ("latest", "finalized") else "0x" + "cd" * 32
            r = {"number": hex(n), "hash": h, "timestamp": hex(1_797_600_000)}
        elif m == "eth_getTransactionByHash":
            r = {"from": A, "nonce": "0x5ca", "to": TOKEN} if self.tx else None
        elif m == "eth_getTransactionReceipt":
            r = self.receipt
        elif m == "eth_getTransactionCount":
            r = hex(self.nonce_count)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": r})


def evm(node, finality=FinalityMode.FINALIZED_TAG, confirmations=12):
    pool = ProviderPool(
        "ethereum-sepolia",
        [Endpoint("https://n.test")],
        httpx.AsyncClient(transport=httpx.MockTransport(node.handle)),
    )
    return EvmAdapter("ethereum-sepolia", 11155111, finality, confirmations, pool)


def receipt(status="0x1", logs=None):
    return {
        "status": status,
        "blockNumber": hex(12364895),
        "blockHash": BH,
        "from": A,
        "to": B,
        "gasUsed": "0x1",
        "logs": logs if logs is not None else [erc20_log(390, B, A, 100000)],
    }


async def test_evm_confirmed_not_final():
    o = await evm(EvmTxNode(receipt())).observe_transaction(TX)
    assert o.mined and o.success and o.canonical and not o.final
    assert o.confirmations == 13 and o.block.number == 12364895 and o.nonce == 1482
    [tr] = o.transfers
    assert tr.contract == TOKEN and tr.amount == 100000 and tr.log_index == 390
    assert tr.from_address == "0xe20534a32f9162488a90026F268a74fBE28d272D"  # checksummed


async def test_evm_final_by_tag_and_by_confirmations():
    assert (await evm(EvmTxNode(receipt(), finalized=12364895)).observe_transaction(TX)).final
    node = EvmTxNode(receipt(), head=12364895 + 11)
    assert (await evm(node, FinalityMode.CONFIRMATIONS, 12).observe_transaction(TX)).final
    node = EvmTxNode(receipt(), head=12364895 + 10)
    assert not (await evm(node, FinalityMode.CONFIRMATIONS, 12).observe_transaction(TX)).final


async def test_evm_receipt_from_orphaned_block_is_not_canonical():
    node = EvmTxNode(receipt(), canonical_hash="0x" + "ee" * 32, finalized=99999999)
    o = await evm(node).observe_transaction(TX)
    assert o.mined and not o.canonical and not o.final


async def test_evm_reverted_has_no_transfers():
    o = await evm(EvmTxNode(receipt("0x0"))).observe_transaction(TX)
    assert o.success is False and o.transfers == [] and "reverted" in o.failure_reason


async def test_evm_log_filtering():
    nft = {**erc20_log(1, A, B, 5), "topics": [TRANSFER_TOPIC, t(A), t(B), t("0x05")], "data": "0x"}
    approval = {**erc20_log(2, A, B, 5), "topics": ["0x8c5be1e5" + "0" * 56, t(A), t(B)]}
    logs = [
        erc20_log(0, A, B, 7),
        nft,
        approval,
        erc20_log(3, A, B, 9, removed=True),
        erc20_log(4, "0x" + "0" * 40, B, 11),
    ]  # mint
    o = await evm(EvmTxNode(receipt(logs=logs))).observe_transaction(TX)
    assert [(x.log_index, x.amount) for x in o.transfers] == [(0, 7), (4, 11)]
    assert o.transfers[1].from_address == "0x" + "0" * 40


async def test_evm_pending_and_unknown():
    o = await evm(EvmTxNode(None)).observe_transaction(TX)
    assert o.found and not o.mined and o.nonce == 1482
    o = await evm(EvmTxNode(None, tx=False)).observe_transaction(TX)
    assert not o.found and not o.mined


async def test_evm_nonce_used():
    assert await evm(EvmTxNode(nonce_count=1483)).nonce_used(A, 1482)
    assert not await evm(EvmTxNode(nonce_count=1482)).nonce_used(A, 1482)


# -- TRON: payloads captured from Nile tx 839e851d... --------------------------------------------

NILE_TX = "839e851d52cfcb619740a10ccbcc919625a3708a3f935da951d13dd5e2ce53c7"
INFO = {
    "id": NILE_TX,
    "fee": 345000,
    "blockNumber": 73691156,
    "blockTimeStamp": 1797623937000,
    "contractResult": ["00" * 32],
    "receipt": {"energy_usage_total": 14650, "net_fee": 345000, "result": "SUCCESS"},
    "contract_address": "41eca9bc828a3005b9a3b909f2cc5c2a54794de05f",
    "log": [
        {
            "address": "eca9bc828a3005b9a3b909f2cc5c2a54794de05f",
            "topics": [
                TRANSFER_TOPIC[2:],
                "000000000000000000000000187d6be0edc4fbb6b867959a5be1e0465f99815f",
                "000000000000000000000000f999a63f31d39086b10c5d73439a6252dc705d43",
            ],
            "data": "000000000000000000000000000000000000000000000000000000000158d940",
        }
    ],
}
TXBODY = {
    "ret": [{"contractRet": "SUCCESS"}],
    "raw_data": {
        "contract": [
            {
                "type": "TriggerSmartContract",
                "parameter": {
                    "value": {
                        "owner_address": "TCChU6ScbXWfjnTLWj2NnQpWtSwKb1BcP7",
                        "contract_address": "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf",
                    }
                },
            }
        ]
    },
}


class TronTxNode:
    def __init__(self, info=INFO, solid=None, tx=TXBODY, head=73691210):
        self.info, self.solid, self.tx, self.head = info, solid, tx, head

    def handle(self, request):
        path = request.url.path
        if path.endswith("getnowblock"):
            return httpx.Response(
                200,
                json={
                    "blockID": "00" * 32,
                    "block_header": {"raw_data": {"number": self.head, "timestamp": 1797624000000}},
                },
            )
        if path == "/walletsolidity/gettransactioninfobyid":
            return httpx.Response(200, json=self.solid or {})
        if path == "/wallet/gettransactioninfobyid":
            return httpx.Response(200, json=self.info or {})
        if path == "/wallet/gettransactionbyid":
            return httpx.Response(200, json=self.tx or {})
        if path == "/wallet/getblock":
            return httpx.Response(200, json={"blockID": "0000000004647014abbf5935" + "00" * 20})
        return httpx.Response(404)


def tron(node):
    pool = ProviderPool(
        "tron-nile",
        [Endpoint("https://nile.test")],
        httpx.AsyncClient(transport=httpx.MockTransport(node.handle)),
    )
    return TronAdapter("tron-nile", pool)


async def test_tron_success_decodes_trc20_transfer():
    o = await tron(TronTxNode()).observe_transaction(NILE_TX)
    assert o.mined and o.success and not o.final and o.confirmations == 55
    assert o.sender == "TCChU6ScbXWfjnTLWj2NnQpWtSwKb1BcP7" and o.block.number == 73691156
    [tr] = o.transfers
    assert tr.contract == "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
    assert tr.from_address == "TCChU6ScbXWfjnTLWj2NnQpWtSwKb1BcP7"
    assert tr.to_address == "TYiyKa9hSJRHfxSGC5sMEjK1yff5wq4bvC" and tr.amount == 22_600_000


async def test_tron_final_when_solidified():
    o = await tron(TronTxNode(solid=INFO)).observe_transaction(NILE_TX)
    assert o.final


async def test_tron_revert_and_out_of_energy():
    for result in ("REVERT", "OUT_OF_ENERGY"):
        info = {
            **INFO,
            "result": "FAILED",
            "resMessage": "5452433230",
            "receipt": {**INFO["receipt"], "result": result},
        }
        o = await tron(TronTxNode(info=info)).observe_transaction(NILE_TX)
        assert o.success is False and o.transfers == [] and o.failure_reason.startswith(result)


async def test_tron_unknown_and_pending():
    o = await tron(TronTxNode(info=None, tx=None)).observe_transaction(NILE_TX)
    assert not o.found and not o.mined
    o = await tron(TronTxNode(info=None)).observe_transaction(NILE_TX)
    assert o.found and not o.mined and o.sender == "TCChU6ScbXWfjnTLWj2NnQpWtSwKb1BcP7"


# -- scanning (Phase 4) ---------------------------------------------------------------------------

WATCH = "0xDaE72093a77F38C6B98A4dcc89115A06941896B8"
OTHER = "0xe20534a32f9162488a90026F268a74fBE28d272D"


class EvmLogNode:
    """getLogs with a provider-style range cap (HTTP 400 + JSON-RPC error) and optional reorg."""

    def __init__(self, logs, max_range=100, flip_end_hash_times=0):
        self.logs, self.max_range = logs, max_range
        self.flips = flip_end_hash_times
        self.ranges = []
        self.end_reads = 0

    def handle(self, request):
        body = json.loads(request.content)
        m, p = body["method"], body["params"]
        if m == "eth_chainId":
            r = hex(11155111)
        elif m == "eth_getBlockByNumber":
            n = int(p[0], 16) if p[0].startswith("0x") else 5000
            self.end_reads += 1
            flip = self.flips > 0 and self.end_reads % 2 == 0
            if flip:
                self.flips -= 1
            r = {"number": hex(n), "hash": "0x" + ("ee" if flip else "aa") * 32, "timestamp": "0x1"}
        elif m == "eth_getLogs":
            f = p[0]
            a, b = int(f["fromBlock"], 16), int(f["toBlock"], 16)
            if b - a + 1 > self.max_range:
                return httpx.Response(
                    400,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "error": {
                            "code": 35,
                            "message": f"ranges over {self.max_range} blocks are not supported",
                        },
                    },
                )
            self.ranges.append((a, b))
            want = (
                {x.lower() for x in (f["topics"][1] or f["topics"][2] or [])}
                if len(f["topics"]) > 1
                else None
            )
            r = []
            for log in self.logs:
                n = int(log["blockNumber"], 16)
                if not a <= n <= b:
                    continue
                pos = 1 if f["topics"][1] else 2
                if want is not None and log["topics"][pos].lower() not in want:
                    continue
                r.append(log)
        else:
            r = None
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": r})


def mk(n, i, frm, to, amount, txh="0x" + "12" * 32, address=TOKEN):
    return {
        **erc20_log(i, frm, to, amount, address),
        "blockNumber": hex(n),
        "blockHash": "0x" + "bb" * 32,
        "transactionHash": txh,
    }


async def test_evm_scan_learns_provider_range_and_filters():
    logs = [
        mk(4100, 0, OTHER, WATCH, 5),  # incoming
        mk(4300, 1, WATCH, OTHER, 6, txh="0x" + "34" * 32),  # outgoing
        mk(4300, 2, OTHER, OTHER, 7, txh="0x" + "56" * 32),  # not ours
        mk(4400, 0, OTHER, WATCH, 8, txh="0x" + "78" * 32, address=OTHER),  # unapproved token
    ]
    node = EvmLogNode(logs, max_range=100)
    adapter = evm(node)
    res = await adapter.scan(4001, 4500, [TOKEN], {WATCH})
    assert [(f.block_number, f.transfer.amount) for f in res.transfers] == [(4100, 5), (4300, 6)]
    assert adapter.pool.endpoints[0].log_range == 100  # learned from the error message
    assert all(b - a + 1 <= 100 for a, b in node.ranges)
    assert res.end.number == 4500 and res.block_hashes[4100] == "0x" + "bb" * 32


async def test_evm_scan_retries_when_end_block_changes():
    node = EvmLogNode([mk(4100, 0, OTHER, WATCH, 5)], max_range=10_000, flip_end_hash_times=1)
    res = await evm(node).scan(4001, 4500, [TOKEN], {WATCH})
    assert len(res.transfers) == 1 and node.end_reads == 4  # one retry


async def test_evm_scan_without_watched_addresses_skips_logs():
    node = EvmLogNode([mk(4100, 0, OTHER, WATCH, 5)])
    res = await evm(node).scan(4001, 4500, [TOKEN], set())
    assert res.transfers == [] and node.ranges == []


class TronChainNode(TronTxNode):
    def __init__(self, hashes: dict[int, str], parents: dict[int, str], infos: dict[int, list]):
        super().__init__()
        self.hashes, self.parents, self.infos = hashes, parents, infos

    def handle(self, request):
        path = request.url.path
        body = json.loads(request.content or b"{}")
        if path == "/wallet/getblock":
            n = int(body["id_or_num"])
            return httpx.Response(
                200,
                json={
                    "blockID": self.hashes[n],
                    "block_header": {
                        "raw_data": {
                            "number": n,
                            "parentHash": self.parents[n],
                            "timestamp": 1797624000000,
                        }
                    },
                },
            )
        if path == "/wallet/gettransactioninfobyblocknum":
            return httpx.Response(200, json=self.infos.get(body["num"], []))
        return super().handle(request)


async def test_tron_scan_follows_parent_chain_and_stops_at_break():
    hashes = {n: f"{n:064x}" for n in range(100, 106)}
    parents = {n: f"{n - 1:064x}" for n in range(100, 106)}
    parents[104] = "ff" * 32  # block 104 doesn't extend 103: reorg in progress
    info = {**INFO, "blockNumber": 101}
    node = TronChainNode(hashes, parents, {101: [info]})
    res = await tron(node).scan(
        100,
        105,
        ["TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"],
        {"TYiyKa9hSJRHfxSGC5sMEjK1yff5wq4bvC"},
        expected_parent=f"{99:064x}",
    )
    assert res.end.number == 103 and sorted(res.block_hashes) == [100, 101, 102, 103]
    [f] = res.transfers
    assert f.block_number == 101 and f.tx_hash == NILE_TX and f.transfer.amount == 22_600_000

    # The first block not extending the cursor -> nothing advances.
    res = await tron(node).scan(
        100,
        102,
        ["TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"],
        {"TYiyKa9hSJRHfxSGC5sMEjK1yff5wq4bvC"},
        expected_parent="00" * 32,
    )
    assert res.end.number == 99 and res.transfers == []
