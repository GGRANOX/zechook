"""Create one Orchard account per regtest wallet and give the customer test coins.

Run after scripts/regtest_up.sh. Regtest coins only; nothing here touches a real network.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zechook.rpc import ZcashRPC  # noqa: E402

NODES = {"shop": 18432, "customer": 18442, "miner": 18462}
rpc = {n: ZcashRPC(f"http://127.0.0.1:{p}", "zechook", "regtest-only") for n, p in NODES.items()}


def addr(n: str) -> str:
    return rpc[n].call("z_getaddressforaccount", 0, ["orchard"], 0)["address"]


for r in rpc.values():
    if not r.call("z_listaccounts"):
        r.call("z_getnewaccount")
for _ in range(60):
    if all(len(r.call("getpeerinfo")) >= 2 for r in rpc.values()):
        break
    time.sleep(1)

miner = rpc["miner"]
miner.call("generate", 110)
op = miner.call("z_shieldcoinbase", "*", addr("miner"), None, 100, None, "AllowLinkingAccountAddresses")
miner.wait_operation(op["opid"])
miner.call("generate", 1)
time.sleep(2)
# Five separate 0.4 notes (to five diversified addresses of the same customer account), so the
# customer can make several payments in a row without waiting for change to confirm.
outs = [{"address": rpc["customer"].call("z_getaddressforaccount", 0, ["orchard"], i)["address"], "amount": 0.4}
        for i in range(5)]
txid = miner.wait_operation(miner.call("z_sendmany", addr("miner"), outs, 1, None, "FullPrivacy"))
miner.call("generate", 1)
time.sleep(3)
bal = rpc["customer"].call("z_getbalanceforaccount", 0)["pools"]["orchard"]["valueZat"]
print(f"customer funded with {bal / 1e8} regtest ZEC (Orchard), tx {txid[:16]}…, height {miner.call('getblockcount')}")
