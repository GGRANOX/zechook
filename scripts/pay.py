"""Pay a ZIP-321 payment request from the regtest customer wallet, like a wallet app would.

    python scripts/pay.py 'zcash:uregtest1...?amount=0.125&memo=...'  [--amount 0.05]

The URI is parsed and validated with zechook.zip321, then sent with
z_sendmany (FullPrivacy: Orchard to Orchard, memo included).
"""

import argparse
import sys
import time
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zechook import zip321  # noqa: E402
from zechook.rpc import ZcashRPC  # noqa: E402


def pay(uri: str, override_zat: int | None = None, rpc_url: str = "http://127.0.0.1:18442") -> str:
    rpc = ZcashRPC(rpc_url, "zechook", "regtest-only")
    payments = zip321.parse(uri, network="regtest")
    src = rpc.call("z_getaddressforaccount", 0, ["orchard"], 0)["address"]
    outputs = []
    for p in payments:
        zat = override_zat if override_zat is not None else p.amount_zat
        out = {"address": p.address, "amount": float(Decimal(zat) / Decimal(100_000_000))}
        if p.memo is not None:
            out["memo"] = p.memo.hex()
        outputs.append(out)
    for attempt in range(10):
        try:
            return rpc.wait_operation(rpc.call("z_sendmany", src, outputs, 1, None, "FullPrivacy"))
        except Exception as exc:  # spendable notes still unconfirmed: wait for the next block
            if "different pool" not in str(exc) and "Insufficient" not in str(exc) or attempt == 9:
                raise
            time.sleep(3)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("uri")
    ap.add_argument("--amount", help="pay a different amount (to test under/overpayment)")
    a = ap.parse_args()
    txid = pay(a.uri, zip321.str_to_zat(a.amount) if a.amount else None)
    print("sent", txid)
