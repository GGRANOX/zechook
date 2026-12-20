"""ZecHook command line.

    zechook init     --db shop.db                 create API key + webhook secret (printed once)
    zechook webhook  --db shop.db add URL         register a webhook endpoint
    zechook serve    --db shop.db [--port 8090]   run the API, payment pages and watcher
    zechook uri parse 'zcash:...'                 validate a ZIP-321 payment request
    zechook uri build ADDRESS [--amount] [--memo] [--message]
    zechook address  ADDRESS                      decode an address (type, network, receivers)
    zechook verify   --secret S --header H --body-file F   check a webhook signature
    zechook events   --db shop.db                 list events and delivery state

The merchant node's RPC credentials come from the environment:
ZECHOOK_RPC_URL (default http://127.0.0.1:8232), ZECHOOK_RPC_USER, ZECHOOK_RPC_PASSWORD.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from . import zip321
from .encoding import AddressError, parse_address


def _store(path: str):
    from .store import Store

    return Store(path)


def cmd_init(a) -> int:
    store = _store(a.db)
    try:
        os.chmod(a.db, 0o600)
    except OSError:
        pass
    api_key, secret = store.initialize()
    print("Initialized", a.db)
    print("API key (shown once, store it in your app's secrets):", api_key)
    print("Webhook signing secret (give it to your webhook receiver):", secret)
    return 0


def cmd_webhook(a) -> int:
    store = _store(a.db)
    if a.action == "add":
        if not a.url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            print("refusing plain-http webhook URL outside localhost; use https://", file=sys.stderr)
            return 2
        store.add_endpoint(a.url)
    for ep in store.endpoints():
        print(ep["id"], ep["url"])
    return 0


def cmd_serve(a) -> int:
    from .gateway import Gateway
    from .node import ZcashdNode
    from .rpc import ZcashRPC
    from .server import App, serve, wait_forever
    from .webhooks import Dispatcher

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    rpc = ZcashRPC(
        os.environ.get("ZECHOOK_RPC_URL", "http://127.0.0.1:8232"),
        os.environ.get("ZECHOOK_RPC_USER", ""),
        os.environ.get("ZECHOOK_RPC_PASSWORD", ""),
        read_only=True,
    )
    store = _store(a.db)
    store.webhook_secret()  # fail early if not initialized
    node = ZcashdNode(rpc, account=a.account)
    app = App(store, Gateway(store, node, confirmations=a.confirmations), Dispatcher(store), a.poll)
    httpd = serve(app, a.host, a.port)
    print(f"ZecHook on http://{a.host}:{a.port}  network={node.network}  height={node.height()}  "
          f"confirmations={a.confirmations}", flush=True)
    wait_forever(httpd, app)
    return 0


def _print_payments(payments) -> None:
    for i, p in enumerate(payments):
        info = parse_address(p.address)
        print(f"payment {i}:")
        print(f"  address   {p.address[:24]}…  ({info.kind}, {info.network}, receivers: {', '.join(info.receivers)})")
        print(f"  amount    {zip321.zat_to_str(p.amount_zat) + ' ZEC' if p.amount_zat is not None else '(payer chooses)'}")
        if p.memo is not None:
            text = zip321.memo_text(p.memo)
            print(f"  memo      {text!r}" if text is not None else f"  memo      {len(p.memo)} binary bytes")
        if p.label:
            print(f"  label     {p.label}")
        if p.message:
            print(f"  message   {p.message}")
        if p.asset is not None:
            print(f"  req-asset {len(p.asset)} bytes")


def cmd_uri(a) -> int:
    try:
        if a.action == "parse":
            payments = zip321.parse(a.value, network=a.network)
            print(f"VALID ZIP-321 request with {len(payments)} payment(s)")
            _print_payments(payments)
            if a.json:
                print(json.dumps([{"address": p.address, "amount_zat": p.amount_zat,
                                   "memo": zip321.memo_text(p.memo), "message": p.message} for p in payments]))
        else:
            p = zip321.Payment(
                address=a.value,
                amount_zat=zip321.str_to_zat(a.amount) if a.amount else None,
                memo=a.memo.encode() if a.memo is not None else None,
                message=a.message,
                label=a.label,
            )
            uri = zip321.build([p], network=a.network)
            print(uri)
            if a.qr:
                import segno

                segno.make(uri, error="m").save(a.qr, scale=8, border=2)
                print("QR code written to", a.qr)
    except zip321.Zip321Error as exc:
        print("INVALID:", exc)
        return 1
    return 0


def cmd_address(a) -> int:
    try:
        info = parse_address(a.address)
    except AddressError as exc:
        print("INVALID:", exc)
        return 1
    print(json.dumps({"kind": info.kind, "network": info.network, "receivers": list(info.receivers),
                      "shielded": info.shielded}, indent=2))
    return 0


def cmd_verify(a) -> int:
    from .webhooks import SignatureError, verify

    body = open(a.body_file, "rb").read()
    try:
        event = verify(a.secret, a.header, body, tolerance=a.tolerance)
    except SignatureError as exc:
        print("REJECTED:", exc)
        return 1
    print("OK", event["type"], event["id"])
    return 0


def cmd_events(a) -> int:
    store = _store(a.db)
    for d in store.deliveries():
        print(f"{d['type']:24} {d['event_id']}  {d['status']:9} attempts={d['attempts']}  {d['url']}"
              + (f"  last_error={d['last_error']}" if d["last_error"] else ""))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="zechook", description="Shielded Zcash payment notifications.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("--db", required=True)
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("webhook")
    p.add_argument("--db", required=True)
    p.add_argument("action", choices=["add", "list"])
    p.add_argument("url", nargs="?")
    p.set_defaults(fn=cmd_webhook)

    p = sub.add_parser("serve")
    p.add_argument("--db", required=True)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--account", type=int, default=0)
    p.add_argument("--confirmations", type=int, default=3)
    p.add_argument("--poll", type=float, default=2.0)
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("uri")
    p.add_argument("action", choices=["parse", "build"])
    p.add_argument("value", help="URI to parse, or address to build a request for")
    p.add_argument("--network", choices=["main", "test", "regtest"])
    p.add_argument("--amount")
    p.add_argument("--memo")
    p.add_argument("--message")
    p.add_argument("--label")
    p.add_argument("--qr", help="write a PNG/SVG QR code to this file")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_uri)

    p = sub.add_parser("address")
    p.add_argument("address")
    p.set_defaults(fn=cmd_address)

    p = sub.add_parser("verify")
    p.add_argument("--secret", required=True)
    p.add_argument("--header", required=True)
    p.add_argument("--body-file", required=True)
    p.add_argument("--tolerance", type=int, default=300)
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("events")
    p.add_argument("--db", required=True)
    p.set_defaults(fn=cmd_events)

    a = ap.parse_args(argv)
    os.umask(0o077)  # the database, its WAL files and QR files are private to this user
    if a.cmd == "webhook" and a.action == "add" and not a.url:
        ap.error("webhook add needs a URL")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
