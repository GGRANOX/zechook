"""Minimal zcashd JSON-RPC client.

ZecHook only ever *reads* the merchant wallet: the client used by the gateway
is created with ``read_only=True`` and refuses every method that could move
funds or export keys. Tests and the demo payer use a full client.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from decimal import Decimal

# Methods the gateway is allowed to call on the merchant node. Nothing here can
# spend, sign, export a key or change wallet settings beyond deriving a new
# receiving address (z_getaddressforaccount).
READ_ONLY_METHODS = frozenset(
    {
        "getblockchaininfo",
        "getblockcount",
        "getblockhash",
        "getblockheader",
        "getrawmempool",
        "getnetworkinfo",
        "getrawtransaction",
        "z_listaccounts",
        "z_getaddressforaccount",
        "z_listreceivedbyaddress",
        "z_viewtransaction",
        "listaddresses",
    }
)


class RPCError(RuntimeError):
    pass


class ForbiddenMethod(RPCError):
    pass


class ZcashRPC:
    def __init__(self, url: str, user: str, password: str, timeout: float = 60, read_only: bool = False):
        self.url = url
        self.auth = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.timeout = timeout
        self.read_only = read_only
        # Local RPC must never go through an HTTP proxy.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method: str, *params, retries: int = 20):
        if self.read_only and method not in READ_ONLY_METHODS:
            raise ForbiddenMethod(f"{method} is not allowed on a read-only connection")
        for attempt in range(retries):
            try:
                return self._call(method, *params)
            except urllib.error.HTTPError:
                raise
            except (ConnectionError, urllib.error.URLError, TimeoutError):
                if attempt == retries - 1:
                    raise
                time.sleep(1.5)

    def _call(self, method: str, *params):
        body = json.dumps({"jsonrpc": "1.0", "id": "zechook", "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(
            self.url, data=body, headers={"Authorization": f"Basic {self.auth}", "Content-Type": "text/plain"}
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read(), parse_float=Decimal)
        except urllib.error.HTTPError as exc:  # zcashd returns 500 with a JSON error body
            raw = exc.read()
            try:
                data = json.loads(raw, parse_float=Decimal)
            except ValueError:
                raise RPCError(f"{method}: HTTP {exc.code}") from exc
        if data.get("error"):
            raise RPCError(f"{method}: {data['error'].get('message')}")
        return data["result"]

    def wait_operation(self, opid: str, timeout: float = 180) -> str:
        """Wait for an async z_* operation; return its txid."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            res = self.call("z_getoperationresult", [opid])
            if res:
                r = res[0]
                if r["status"] == "success":
                    return r["result"]["txid"]
                raise RPCError(f"operation failed: {r.get('error', {}).get('message')}")
            time.sleep(0.4)
        raise RPCError("operation timed out")
