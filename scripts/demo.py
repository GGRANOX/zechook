"""End-to-end demo on the local regtest chain. Every step is real: real zcashd
wallets, real Orchard transactions, real HTTP webhooks. Output goes to demo-out/.

Prerequisites: scripts/regtest_up.sh && python scripts/bootstrap.py

Scenarios:
  A  Latte, paid in full -> invoice.paid -> shop ships
  B  Hoodie, underpaid then topped up -> invoice.partially_paid, then invoice.paid
  C  a second webhook endpoint is down at first -> retries, then delivered
  D  Ticket, nobody pays in time -> invoice.expired; the customer then pays late with a refund
     address in the encrypted memo -> payment.late with a ready refund request; the shop's wallet
     pays it and the customer receives the refund
  E  a forged and a replayed webhook are rejected by the shop
  F  privacy checks: one fresh address per invoice, nothing readable on chain, read-only RPC
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from pay import pay  # noqa: E402

from zechook import zip321  # noqa: E402
from zechook.rpc import ForbiddenMethod, ZcashRPC  # noqa: E402
from zechook.webhooks import sign  # noqa: E402

OUT = ROOT / "demo-out"
PY = sys.executable
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
T0 = time.time()
LOG = []
LOG_TXIDS: list[str] = []
procs: dict[str, subprocess.Popen] = {}


def log(kind: str, **kw) -> None:
    entry = {"t": round(time.time() - T0, 2), "kind": kind, **kw}
    LOG.append(entry)
    print(json.dumps(entry, ensure_ascii=False)[:220], flush=True)
    with open(OUT / "demo-log.jsonl", "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def http(method: str, url: str, body=None, headers=None, raw: bytes | None = None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with NOPROXY.open(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def start(name: str, args: list[str], env: dict) -> None:
    f = open(OUT / f"{name}.log", "w")
    procs[name] = subprocess.Popen(args, cwd=ROOT, env={**os.environ, **env}, stdout=f, stderr=subprocess.STDOUT)


def stop_all() -> None:
    for p in procs.values():
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()


shop_rpc = ZcashRPC("http://127.0.0.1:18432", "zechook", "regtest-only")
API = "http://127.0.0.1:8090"
SHOP = "http://127.0.0.1:8099"


def height() -> int:
    return int(shop_rpc.call("getblockcount"))


def invoice(api_key: str, inv_id: str) -> dict:
    return http("GET", f"{API}/v1/invoices/{inv_id}", headers={"Authorization": f"Bearer {api_key}"})[1]


def wait_status(api_key: str, inv_id: str, wanted: set[str], timeout: float = 120) -> dict:
    last = None
    end = time.time() + timeout
    while time.time() < end:
        inv = invoice(api_key, inv_id)
        conf = max([p["confirmations"] for p in inv["payments"]] or [0])
        if (inv["status"], conf) != last:
            last = (inv["status"], conf)
            log("invoice_state", invoice=inv_id, status=inv["status"], received=inv["received_zat"],
                confirmed=inv["confirmed_zat"], confirmations=conf, height=height())
        if inv["status"] in wanted:
            return inv
        time.sleep(0.5)
    raise TimeoutError(f"{inv_id} never reached {wanted}")


def order(item: str, price: str, ttl: int = 900) -> dict:
    code, o = http("POST", f"{SHOP}/orders", {"item": item, "price": price, "ttl": ttl})
    assert code == 201, o
    log("order", order_id=o["order_id"], item=item, price=price, invoice=o["invoice"], uri=o["payment_uri"],
        pay_url=o["pay_url"])
    return o


def customer_pays(o: dict, amount: str | None = None, note: str = "") -> str:
    parsed = zip321.parse(o["payment_uri"], network="regtest")[0]
    log("wallet_parsed_uri", invoice=o["invoice"], address=parsed.address, amount=zip321.zat_to_str(parsed.amount_zat),
        memo=zip321.memo_text(parsed.memo))
    txid = pay(o["payment_uri"], zip321.str_to_zat(amount) if amount else None)
    LOG_TXIDS.append(txid)
    log("customer_paid", invoice=o["invoice"], amount=amount or zip321.zat_to_str(parsed.amount_zat), txid=txid,
        height=height(), note=note)
    return txid


def shop_orders() -> dict:
    return {o["order_id"]: o["status"] for o in http("GET", f"{SHOP}/orders")[1]}


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    db = OUT / "shop.db"
    init = subprocess.run([PY, "-m", "zechook", "init", "--db", str(db)], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout
    api_key = re.search(r"zk_[A-Za-z0-9_\-]+", init).group(0)
    secret = re.search(r"whsec_[A-Za-z0-9_\-]+", init).group(0)
    log("cmd", cmd="zechook init --db shop.db", out="API key + webhook secret created (hidden)")
    for url in ("http://127.0.0.1:8099/zechook", "http://127.0.0.1:8098/hook"):
        subprocess.run([PY, "-m", "zechook", "webhook", "--db", str(db), "add", url], cwd=ROOT, check=True,
                       capture_output=True)
        log("cmd", cmd=f"zechook webhook add {url}")
    rpc_env = {"ZECHOOK_RPC_URL": "http://127.0.0.1:18432", "ZECHOOK_RPC_USER": "zechook",
               "ZECHOOK_RPC_PASSWORD": "regtest-only"}
    start("gateway", [PY, "-m", "zechook", "serve", "--db", str(db), "--confirmations", "3", "--poll", "1"], rpc_env)
    start("shop", [PY, "examples/merchant_shop.py", "--port", "8099"],
          {"ZECHOOK_API": API, "ZECHOOK_API_KEY": api_key, "ZECHOOK_WEBHOOK_SECRET": secret})
    start("miner", [PY, "scripts/miner.py", "4"], {})
    time.sleep(3)
    log("cmd", cmd="zechook serve --db shop.db --confirmations 3",
        out=http("GET", f"{API}/healthz")[1])
    log("note", text="analytics webhook endpoint :8098 is DOWN for now")

    try:
        # ---------------------------------------------------------------- A
        log("scene", id="A", title="Latte, paid in full")
        a = order("Latte", "0.125")
        import segno

        segno.make(a["payment_uri"], error="m").save(OUT / "qr-latte.png", scale=8, border=2)
        with NOPROXY.open(API + a["pay_url"], timeout=10) as r:
            (OUT / "pay-page-latte.html").write_bytes(r.read())
        log("pay_page", url=a["pay_url"], qr="qr-latte.png")
        customer_pays(a)
        wait_status(api_key, a["invoice"], {"paid"})
        time.sleep(1.5)
        log("shop_orders", orders=shop_orders())

        # ---------------------------------------------------------------- B
        log("scene", id="B", title="Hoodie, underpaid then topped up")
        b = order("Hoodie", "0.2")
        customer_pays(b, amount="0.05", note="customer sends too little")
        wait_status(api_key, b["invoice"], {"partially_paid"})
        time.sleep(1.5)
        log("shop_orders", orders=shop_orders())
        customer_pays(b, amount="0.15", note="customer tops up the rest")
        wait_status(api_key, b["invoice"], {"paid"})
        time.sleep(1.5)
        log("shop_orders", orders=shop_orders())

        # ---------------------------------------------------------------- C
        log("scene", id="C", title="Second webhook endpoint comes back online")
        start("analytics", [PY, "examples/webhook_logger.py", "--port", "8098"], {"ZECHOOK_WEBHOOK_SECRET": secret})
        time.sleep(1)
        log("note", text="analytics endpoint :8098 is UP; ZecHook keeps retrying with backoff until delivered")

        # ---------------------------------------------------------------- D
        log("scene", id="D", title="Ticket: window closes, late payment, private refund")
        c = order("Concert ticket", "0.03", ttl=60)
        log("waiting", seconds=60, text="nobody pays; waiting for the 60 s payment window to close")
        wait_status(api_key, c["invoice"], {"expired"}, timeout=120)
        time.sleep(1.5)
        log("shop_orders", orders=shop_orders())
        # The customer opens the payment page and adds a refund address of their own wallet.
        cust_rpc = ZcashRPC("http://127.0.0.1:18442", "zechook", "regtest-only")
        refund_to = cust_rpc.call("z_getaddressforaccount", 0, ["orchard"], 77)["address"]
        code, res = http("GET", f"{API}{c['pay_url']}/uri?refund={refund_to}")
        memo = zip321.memo_text(zip321.parse(res["uri"])[0].memo)
        log("refund_address_added", invoice=c["invoice"], refund_to=refund_to, memo=memo,
            note="the refund address travels inside the encrypted memo")
        customer_pays({**c, "payment_uri": res["uri"]}, note="customer pays after the window closed")
        late = None
        end = time.time() + 60
        while time.time() < end and not late:
            evs = http("GET", f"{API}/v1/events", headers={"Authorization": f"Bearer {api_key}"})[1]
            late = next((e for e in evs if e["type"] == "payment.late" and e["data"]["invoice_id"] == c["invoice"]), None)
            time.sleep(0.5)
        refund = late["data"]["refund"]
        log("event", type="payment.late", invoice=c["invoice"], amount=late["data"]["payment"]["amount"],
            note=late["data"]["note"], refund_to=refund["address"], refund_uri=refund["refund_uri"])
        time.sleep(1.5)
        log("shop_orders", orders=shop_orders())
        # The merchant opens the refund request in the shop's own wallet (ZecHook itself never spends).
        refund_txid = pay(refund["refund_uri"], rpc_url="http://127.0.0.1:18432")
        log("merchant_refunded", txid=refund_txid, amount=refund["amount"], to=refund["address"], height=height())
        end = time.time() + 60
        got = []
        while time.time() < end and not got:
            rows = cust_rpc.call("z_listreceivedbyaddress", refund_to, 0)
            got = [r for r in rows if r["txid"] == refund_txid]
            time.sleep(1)
        view = cust_rpc.call("z_viewtransaction", refund_txid)
        out = next(o for o in view["outputs"] if not o.get("outgoing"))
        log("customer_got_refund", txid=refund_txid, amount=str(out["value"]), to_own_address=out["address"] == refund_to,
            memo=out.get("memoStr"), height=height())

        # ---------------------------------------------------------------- E
        log("scene", id="E", title="Forged and replayed webhooks are rejected")
        fake = json.dumps({"id": "evt_forged", "type": "invoice.paid", "created": time.time(),
                           "data": {"invoice_id": b["invoice"], "status": "paid",
                                    "metadata": {"order_id": "order-3"}}}).encode()
        code, resp = http("POST", f"{SHOP}/zechook", raw=fake,
                          headers={"ZecHook-Signature": sign("whsec_attacker_guess", fake)})
        log("forged_webhook", http=code, response=resp)
        old = sign(secret, fake, timestamp=int(time.time()) - 3600)
        code, resp = http("POST", f"{SHOP}/zechook", raw=fake, headers={"ZecHook-Signature": old})
        log("replayed_webhook", http=code, response=resp)
        log("shop_orders", orders=shop_orders())

        # ---------------------------------------------------------------- F
        log("scene", id="F", title="Privacy checks")
        invs = http("GET", f"{API}/v1/invoices", headers={"Authorization": f"Bearer {api_key}"})[1]
        addrs = [i["address"] for i in invs]
        log("unlinkable_addresses", count=len(addrs), distinct=len(set(addrs)),
            addresses=[x[:22] + "…" + x[-6:] for x in addrs])
        bal = shop_rpc.call("z_getbalanceforaccount", 0)["pools"]["orchard"]["valueZat"]
        log("one_wallet_account", orchard_balance_zat=bal)
        raw = shop_rpc.call("gettransaction", LOG_TXIDS[0])["hex"]
        tx = shop_rpc.call("decoderawtransaction", raw)
        log("chain_view", txid=LOG_TXIDS[0], transparent_inputs=len(tx["vin"]), transparent_outputs=len(tx["vout"]),
            orchard_actions=len(tx["orchard"]["actions"]), value_balance=str(tx["orchard"]["valueBalance"]),
            note="no address, amount or memo is visible on chain; only the fee leaves the shielded pool")
        ro = ZcashRPC("http://127.0.0.1:18432", "zechook", "regtest-only", read_only=True)
        try:
            ro.call("z_sendmany", "x", [], 1)
        except ForbiddenMethod as exc:
            log("read_only_rpc", blocked="z_sendmany", error=str(exc))

        # ---------------------------------------------------------------- deliveries
        time.sleep(3)
        out = subprocess.run([PY, "-m", "zechook", "events", "--db", str(db)], cwd=ROOT, capture_output=True, text=True).stdout
        (OUT / "deliveries.txt").write_text(out)
        for line in out.splitlines():
            log("delivery", line=re.sub(r"evt_[0-9a-f]+", "evt_…", line))
    finally:
        stop_all()
    (OUT / "events.json").write_text(json.dumps(
        [e for e in LOG if e["kind"] in ("invoice_state", "event")], indent=2))
    log("done", seconds=round(time.time() - T0))


if __name__ == "__main__":
    main()
