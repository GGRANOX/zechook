"""Signed webhook delivery with retries.

Every event is POSTed as JSON to each registered endpoint with the header

    ZecHook-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<body>")>

Receivers verify it with :func:`verify` (constant-time compare, timestamp
tolerance against replays) and use the event ``id`` to ignore duplicates,
because a delivery may be retried after a timeout.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from .store import Store

log = logging.getLogger("zechook.webhooks")

RETRY_DELAYS = [2, 5, 15, 60, 300, 900, 3600]  # seconds after each failed attempt
SIGNATURE_HEADER = "ZecHook-Signature"


class SignatureError(ValueError):
    pass


def sign(secret: str, body: bytes, timestamp: int | None = None) -> str:
    t = int(time.time() if timestamp is None else timestamp)
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify(secret: str, header: str, body: bytes, tolerance: int = 300, now: float | None = None) -> dict:
    """Check a ZecHook-Signature header; returns the parsed event or raises SignatureError."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        t = int(parts["t"])
        given = parts["v1"]
    except (KeyError, ValueError):
        raise SignatureError("malformed signature header") from None
    now = time.time() if now is None else now
    if abs(now - t) > tolerance:
        raise SignatureError("timestamp outside tolerance (possible replay)")
    expected = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, given):
        raise SignatureError("signature mismatch")
    return json.loads(body)


def _opener_for(url: str):
    host = urllib.parse.urlsplit(url).hostname or ""
    if host in ("127.0.0.1", "localhost", "::1"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


class Dispatcher:
    def __init__(self, store: Store, timeout: float = 5, clock=time.time):
        self.store = store
        self.timeout = timeout
        self.clock = clock

    def run_once(self) -> list[dict]:
        """Attempt every due delivery once. Returns a log of the attempts."""
        attempts = []
        secret = self.store.webhook_secret()
        for d in self.store.due_deliveries(self.clock()):
            event = self.store.event(d["event_id"])
            body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode()
            req = urllib.request.Request(
                d["url"],
                data=body,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "ZecHook/0.1",
                    "ZecHook-Event-Id": event["id"],
                    SIGNATURE_HEADER: sign(secret, body),
                },
            )
            n = d["attempts"] + 1
            error = None
            try:
                with _opener_for(d["url"]).open(req, timeout=self.timeout) as resp:
                    code = resp.status
            except urllib.error.HTTPError as exc:
                code, error = exc.code, f"HTTP {exc.code}"
            except (urllib.error.URLError, OSError) as exc:
                code, error = None, f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}"
            if code is not None and 200 <= code < 300:
                self.store.update_delivery(d["event_id"], d["endpoint_id"], status="delivered", attempts=n,
                                           delivered_at=self.clock(), last_error=None)
                result = "delivered"
            elif n > len(RETRY_DELAYS):
                self.store.update_delivery(d["event_id"], d["endpoint_id"], status="failed", attempts=n,
                                           last_error=error)
                result = "failed"
            else:
                delay = RETRY_DELAYS[n - 1]
                self.store.update_delivery(d["event_id"], d["endpoint_id"], attempts=n, last_error=error,
                                           next_attempt_at=self.clock() + delay)
                result = f"retry in {delay}s"
            log.info("webhook %s %s -> %s (%s)", event["type"], d["url"], result, error or code)
            attempts.append({"event": event["type"], "event_id": event["id"], "url": d["url"],
                             "attempt": n, "result": result, "error": error})
        return attempts
