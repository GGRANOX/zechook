"""HTTP API, customer payment page and the background watcher loop.

Merchant API (needs ``Authorization: Bearer <api key>``):

    POST /v1/invoices          {"amount": "0.125", "description": "...", "ttl": 900, "metadata": {...}}
    GET  /v1/invoices          list invoices
    GET  /v1/invoices/<id>     one invoice with its payments
    GET  /v1/events            all events (useful when a webhook endpoint was down)

Public, for the customer (invoice ids are 96-bit random, not guessable):

    GET  /pay/<id>             payment page: QR code, amount, wallet link, live status
    GET  /pay/<id>/qr.svg      QR code of the ZIP-321 payment URI
    GET  /pay/<id>/status      {"status": ..., "received_zat": ...}
    GET  /pay/<id>/uri?refund=<shielded address>
                               payment request whose encrypted memo carries the
                               customer's refund address (see zechook/refunds.py)
"""

from __future__ import annotations

import html
import json
import logging
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from decimal import Decimal, InvalidOperation

import segno

import urllib.parse

from . import refunds, zip321
from .gateway import Gateway
from .store import Store
from .webhooks import Dispatcher

log = logging.getLogger("zechook.server")
MAX_BODY = 16 * 1024


def qr_svg(uri: str, scale: int = 4) -> str:
    return segno.make(uri, error="m").svg_inline(scale=scale, dark="#111", light="#fff")


def parse_amount(value) -> int:
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("amount must be a decimal string like \"0.125\"") from None
    return zip321.str_to_zat(format(d, "f"))


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pay {amount} ZEC</title>
<style>body{{font-family:system-ui,sans-serif;max-width:420px;margin:24px auto;padding:0 16px;color:#111}}
.qr svg{{width:100%;height:auto}} code{{word-break:break-all;font-size:12px}}
.status{{padding:8px 12px;border-radius:8px;background:#f2f2f2;font-weight:600}}
a.btn{{display:block;text-align:center;background:#f4b728;color:#111;padding:12px;border-radius:8px;text-decoration:none;font-weight:700}}</style>
</head><body><h2>Pay {amount} ZEC</h2><p>{description}</p>
<div class="qr">{qr}</div><a class="btn" href="{uri}">Open in wallet</a>
<p>Shielded (Orchard) address, used for this invoice only:</p><code>{address}</code>
<p class="status" id="s">Status: {status}</p>
<details><summary>Add a refund address (optional)</summary>
<p>Shielded payments have no visible sender, so the shop cannot refund you unless you tell it where.
Your address goes inside the encrypted memo: only the shop's wallet can read it.</p>
<input id="r" placeholder="your shielded address (u1... or zs1...)" style="width:100%">
<button id="rb" type="button">Update payment code</button><p id="re"></p></details>
<script>
document.getElementById("rb").addEventListener("click",async()=>{{
const a=document.getElementById("r").value.trim();const r=await fetch("uri?refund="+encodeURIComponent(a));
const j=await r.json();const e=document.getElementById("re");
if(!r.ok){{e.textContent=j.error;return;}}
document.querySelector(".qr").innerHTML=j.qr_svg;document.querySelector("a.btn").href=j.uri;
e.textContent="Payment code updated: refunds go to your address.";}});
async function tick(){{const r=await fetch("status");if(r.ok){{const j=await r.json();
document.getElementById("s").textContent="Status: "+j.status+" ("+(j.received_zat/1e8)+" of {amount} ZEC received)";
if(j.status!=="paid"&&j.status!=="expired")setTimeout(tick,3000);}}}}
setTimeout(tick,3000);
</script></body></html>"""


class App:
    def __init__(self, store: Store, gateway: Gateway, dispatcher: Dispatcher, poll_interval: float = 2.0):
        self.store = store
        self.gateway = gateway
        self.dispatcher = dispatcher
        self.poll_interval = poll_interval
        self._stop = threading.Event()
        self.on_events = []  # callbacks for the demo log

    def loop(self) -> None:
        while not self._stop.is_set():
            try:
                events = self.gateway.poll()
                attempts = self.dispatcher.run_once()
                for cb in self.on_events:
                    cb(events, attempts)
            except Exception:  # keep watching even if the node restarts
                log.exception("watcher error")
            self._stop.wait(self.poll_interval)

    def stop(self) -> None:
        self._stop.set()


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ZecHook/0.1"

        def log_message(self, fmt, *args):  # quiet, no client IPs in logs
            log.debug("%s %s", self.command, self.path.split("?")[0])

        # ------------------------------------------------------ helpers
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                 "connect-src 'self'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, indent=2).encode(), "application/json")

        def _authorized(self) -> bool:
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer ") and app.store.check_api_key(auth[7:].strip()):
                return True
            self._json(401, {"error": "missing or invalid API key"})
            return False

        def _invoice_detail(self, inv) -> dict:
            d = app.gateway.public_invoice(inv)
            d["payments"] = [
                {"txid": p["txid"], "amount_zat": p["amount_zat"], "confirmations": p["confirmations"],
                 "late": bool(p["late"]), "memo": p["memo"]}
                for p in app.store.payments_for(inv.id)
            ]
            return d

        # ------------------------------------------------------ routes
        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path == "/healthz":
                return self._json(200, {"ok": True, "height": app.gateway.node.height(),
                                        "network": app.gateway.node.network})
            m = re.fullmatch(r"/pay/(inv_[A-Za-z0-9_\-]{16})(/qr\.svg|/status|/uri)?", path)
            if m:
                inv = app.store.get_invoice(m.group(1))
                if not inv:
                    return self._json(404, {"error": "not found"})
                uri = app.gateway.payment_uri(inv)
                if m.group(2) == "/qr.svg":
                    return self._send(200, segno.make(uri, error="m").svg_inline(scale=6).encode(), "image/svg+xml")
                if m.group(2) == "/uri":
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    try:
                        uri = app.gateway.payment_uri(inv, (query.get("refund") or [""])[0][:600])
                    except refunds.RefundAddressError as exc:
                        return self._json(400, {"error": str(exc)})
                    return self._json(200, {"uri": uri, "qr_svg": qr_svg(uri)})
                if m.group(2) == "/status":
                    return self._json(200, {"status": inv.status, "received_zat": inv.seen_zat,
                                            "confirmed_zat": inv.confirmed_zat})
                page = PAGE.format(
                    amount=zip321.zat_to_str(inv.amount_zat), description=html.escape(inv.description),
                    qr=qr_svg(uri), uri=html.escape(uri), address=html.escape(inv.address),
                    status=html.escape(inv.status),
                )
                return self._send(200, page.encode(), "text/html; charset=utf-8")
            if not path.startswith("/v1/"):
                return self._json(404, {"error": "not found"})
            if not self._authorized():
                return
            if path == "/v1/invoices":
                return self._json(200, [app.gateway.public_invoice(i) for i in app.store.invoices()])
            m = re.fullmatch(r"/v1/invoices/(inv_[A-Za-z0-9_\-]{16})", path)
            if m:
                inv = app.store.get_invoice(m.group(1))
                return self._json(200, self._invoice_detail(inv)) if inv else self._json(404, {"error": "not found"})
            if path == "/v1/events":
                return self._json(200, app.store.events())
            return self._json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path != "/v1/invoices":
                return self._json(404, {"error": "not found"})
            if not self._authorized():
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._json(413, {"error": "body too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                metadata = body.get("metadata") or {}
                if not isinstance(metadata, dict) or len(json.dumps(metadata)) > 2000:
                    raise ValueError("metadata must be a small JSON object")
                inv = app.gateway.create_invoice(
                    parse_amount(body.get("amount")),
                    description=str(body.get("description", "")),
                    ttl=int(body.get("ttl", 900)),
                    metadata=metadata,
                )
            except (ValueError, TypeError, zip321.Zip321Error) as exc:
                return self._json(400, {"error": str(exc)})
            d = self._invoice_detail(inv)
            d["pay_url"] = f"/pay/{inv.id}"
            return self._json(201, d)

    return Handler


def serve(app: App, host: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    threading.Thread(target=app.loop, name="watcher", daemon=True).start()
    threading.Thread(target=httpd.serve_forever, name="http", daemon=True).start()
    return httpd


def wait_forever(httpd: ThreadingHTTPServer, app: App) -> None:
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        app.stop()
        httpd.shutdown()
