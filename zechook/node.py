"""Read-only view of the merchant's zcashd wallet.

Each invoice gets its own diversified Orchard address from the same wallet
account (``z_getaddressforaccount`` with a fresh diversifier index). On chain,
two diversified addresses of one account cannot be linked to each other, so
customers paying different invoices cannot tell they paid the same shop.

zcashd reports received notes per *account* (``z_listreceivedbyaddress`` on any
of the account's addresses returns all of them), so the receiving diversified
address of each output is read with ``z_viewtransaction``. Results are cached
per txid because they never change.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Protocol

from .encoding import encode_unified
from .rpc import ZcashRPC
from .zip321 import memo_text


@dataclass(frozen=True)
class ReceivedOutput:
    txid: str
    outindex: int
    address: str  # the exact (diversified) address that received the output
    amount_zat: int
    memo: str | None
    confirmations: int
    height: int | None


class Node(Protocol):
    network: str

    def height(self) -> int: ...

    def new_address(self, diversifier_index: int) -> str: ...

    def received_outputs(self) -> list[ReceivedOutput]: ...


class ZcashdNode:
    def __init__(self, rpc: ZcashRPC, account: int = 0):
        if not rpc.read_only:
            raise ValueError("the gateway must use a read-only RPC client")
        self.rpc = rpc
        self.account = account
        self._tx_cache: dict[str, dict[int, tuple[str, str | None]]] = {}
        chain = rpc.call("getblockchaininfo")["chain"]
        self.network = {"main": "main", "test": "test", "regtest": "regtest"}[chain]

    def height(self) -> int:
        return int(self.rpc.call("getblockcount"))

    def new_address(self, diversifier_index: int) -> str:
        res = self.rpc.call("z_getaddressforaccount", self.account, ["orchard"], diversifier_index)
        return res["address"]

    def _default_address(self) -> str:
        return self.new_address(0)

    def _outputs_of(self, txid: str) -> dict[int, tuple[str, str | None]]:
        if txid not in self._tx_cache:
            view = self.rpc.call("z_viewtransaction", txid)
            outs = {}
            for o in view["outputs"]:
                if o.get("outgoing") or o.get("walletInternal"):
                    continue
                idx = int(o.get("action", o.get("output", 0)))
                outs[idx] = (o["address"], o.get("memoStr"))
            self._tx_cache[txid] = outs
        return self._tx_cache[txid]

    def received_outputs(self) -> list[ReceivedOutput]:
        rows = self.rpc.call("z_listreceivedbyaddress", self._default_address(), 0)
        result = []
        for r in rows:
            if r.get("change") or r.get("pool") != "orchard":
                continue
            outindex = int(r.get("outindex", 0))
            addr, memo_str = self._outputs_of(r["txid"]).get(outindex, (None, None))
            if addr is None:
                continue
            memo = memo_str
            if memo is None and r.get("memo"):
                memo = memo_text(bytes.fromhex(r["memo"]))
            result.append(
                ReceivedOutput(
                    txid=r["txid"],
                    outindex=outindex,
                    address=addr,
                    amount_zat=int(r["amountZat"]),
                    memo=memo,
                    confirmations=int(r.get("confirmations", 0)),
                    height=r.get("blockheight"),
                )
            )
        return result


class FakeNode:
    """In-memory node for tests: outputs are added and removed by the test."""

    network = "regtest"

    def __init__(self):
        self.tip = 100
        self.outputs: list[ReceivedOutput] = []
        self._n = 0

    def height(self) -> int:
        return self.tip

    def new_address(self, diversifier_index: int) -> str:
        # A well-formed Orchard-only regtest UA with a fake receiver derived from the index.
        receiver = hashlib.sha256(f"fake-{diversifier_index}".encode()).digest() + bytes(11)
        return encode_unified("uregtest", [(3, receiver)])

    def received_outputs(self) -> list[ReceivedOutput]:
        return [
            ReceivedOutput(o.txid, o.outindex, o.address, o.amount_zat, o.memo,
                           (self.tip - o.height + 1) if o.height else 0, o.height)
            for o in self.outputs
        ]

    def pay(self, address: str, amount_zat: int, memo: str | None = None, mined: bool = True) -> str:
        self._n += 1
        txid = f"{self._n:064x}"
        self.outputs.append(ReceivedOutput(txid, 0, address, amount_zat, memo, 0, self.tip + 1 if mined else None))
        if mined:
            self.tip += 1
        return txid

    def mine(self, n: int = 1) -> None:
        self.tip += n

    def reorg_out(self, txid: str) -> None:
        self.outputs = [o for o in self.outputs if o.txid != txid]
