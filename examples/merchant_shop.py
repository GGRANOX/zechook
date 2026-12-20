"""A tiny shop backend that receives ZecHook webhooks.

It creates an invoice through the ZecHook API when an order is placed and
marks the order paid only when a correctly signed ``invoice.paid`` webhook
arrives. Run:

    ZECHOOK_API=http://127.0.0.1:8090 ZECHOOK_API_KEY=zk_... ZECHOOK_WEBHOOK_SECRET=whsec_... \\
        python examples/merchant_shop.py --port 8099

Endpoints: POST /orders {"item": "Latte", "price": "0.125"} -> order with pay link
           POST /zechook  (webhook receiver)
           GET  /orders
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zechook.webhooks import SignatureError, verify  # noqa: E402

NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ORDERS: dict[str, dict] = {}
SEEN_EVENTS: set[str] = set()
LOCK = threading.Lock()
LOG: list[dict] = []


def api(method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        os.environ.get("ZECHOOK_API", "http://127.0.0.1:8090") + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {os.environ['ZECHOOK_API_KEY']}", "Content-Type": "application/json"},
    )
    with NOPROXY.open(req, timeout=10) as resp:
        return json.loads(resp.read())


def log(kind: str, **kw) -> None:
    entry = {"shop": kind, **kw}
    LOG.append(entry)
    print("[shop]", json.dumps(entry), flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._reply(200, list(ORDERS.values()))

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/orders":
            req = json.loads(body)
            order_id = f"order-{len(ORDERS) + 1}"
            inv = api("POST", "/v1/invoices", {"amount": req["price"], "description": req["item"],
                                               "ttl": int(req.get("ttl", 900)), "metadata": {"order_id": order_id}})
            ORDERS[order_id] = {"order_id": order_id, "item": req["item"], "price": req["price"],
                                "invoice": inv["id"], "status": "awaiting payment"}
            log("order_created", order_id=order_id, invoice=inv["id"])
            return self._reply(201, {**ORDERS[order_id], "payment_uri": inv["payment_uri"], "pay_url": inv["pay_url"]})
        if self.path != "/zechook":
            return self._reply(404, {})
        try:
            event = verify(os.environ["ZECHOOK_WEBHOOK_SECRET"], self.headers.get("ZecHook-Signature", ""), body)
        except SignatureError as exc:
            log("webhook_rejected", reason=str(exc))
            return self._reply(401, {"error": str(exc)})
        with LOCK:
            if event["id"] in SEEN_EVENTS:
                return self._reply(200, {"duplicate": True})
            SEEN_EVENTS.add(event["id"])
        data = event["data"]
        order_id = (data.get("metadata") or {}).get("order_id")
        order = ORDERS.get(order_id)
        log("webhook_ok", type=event["type"], event=event["id"], order_id=order_id)
        if order and event["type"] in ("invoice.paid", "invoice.partially_paid", "invoice.expired", "payment.late"):
            if event["type"] == "invoice.paid":
                order["status"] = "PAID - shipping"
            elif event["type"] == "invoice.partially_paid":
                order["status"] = f"partially paid, missing {data['missing_zat'] / 1e8} ZEC"
            elif event["type"] == "invoice.expired":
                order["status"] = "expired" + (f", refund {data['refund_zat'] / 1e8} ZEC" if data["refund_zat"] else "")
            elif event["type"] == "payment.late":
                r = data["refund"]
                order["status"] = (f"expired, late payment: refund {r['amount']} ZEC ready to pay"
                                   if r["address"] else f"expired, late payment: refund {r['amount']} ZEC, no address")
            if data.get("refund", {}).get("refund_uri"):
                order["refund_uri"] = data["refund"]["refund_uri"]
            log("order_status", order_id=order_id, status=order["status"])
        return self._reply(200, {"ok": True})


def run(port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    a = ap.parse_args()
    run(a.port)
    print(f"shop listening on http://127.0.0.1:{a.port}", flush=True)
    threading.Event().wait()
