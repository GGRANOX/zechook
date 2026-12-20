"""Minimal webhook receiver: verifies the ZecHook signature and prints each event.

    ZECHOOK_WEBHOOK_SECRET=whsec_... python examples/webhook_logger.py --port 8098
"""

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zechook.webhooks import SignatureError, verify  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            event = verify(os.environ["ZECHOOK_WEBHOOK_SECRET"], self.headers.get("ZecHook-Signature", ""), body)
            print(json.dumps({"ok": True, "type": event["type"], "id": event["id"]}), flush=True)
            code = 200
        except SignatureError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}), flush=True)
            code = 401
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8098)
    HTTPServer(("127.0.0.1", ap.parse_args().port), Handler).serve_forever()
