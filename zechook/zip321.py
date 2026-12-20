"""ZIP 321 payment requests: build and strictly parse ``zcash:`` URIs.

Implements the grammar and validation rules of
https://zips.z.cash/zip-0321 (addresses, amounts, memos, labels, messages,
indexed multi-payment requests, ``req-`` parameters). Custom assets
(``req-asset``) are parsed and kept as raw bytes but not interpreted.
"""

from __future__ import annotations

import base64
import re
import urllib.parse
from dataclasses import dataclass, field
from decimal import Decimal

from .encoding import AddressError, parse_address

MAX_ZAT = 21_000_000 * 100_000_000
MEMO_BYTES = 512

_INDEX = r"(?:\.([1-9][0-9]{0,3}))?"
_PARAM_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+\-]*?)" + _INDEX + r"$")
_AMOUNT_RE = re.compile(r"^[0-9]+(?:\.[0-9]{1,8})?$")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_\-]*$")
_UNRESERVED = r"A-Za-z0-9\-._~"
_QCHAR_RE = re.compile(r"^(?:[" + _UNRESERVED + r"!$'()*+,;:@]|%[0-9A-Fa-f]{2})*$")
_KNOWN = {"address", "amount", "memo", "label", "message", "req-asset"}


class Zip321Error(ValueError):
    pass


@dataclass
class Payment:
    address: str
    amount_zat: int | None = None
    memo: bytes | None = None
    label: str | None = None
    message: str | None = None
    asset: bytes | None = None
    other: dict[str, str] = field(default_factory=dict)

    @property
    def amount(self) -> Decimal | None:
        return None if self.amount_zat is None else Decimal(self.amount_zat) / Decimal(100_000_000)


# ------------------------------------------------------------------ helpers


def zat_to_str(zat: int) -> str:
    """Shortest ZIP-321 decimal for an amount in zatoshis (1.5, 0.00012, 3)."""
    if zat < 0 or zat > MAX_ZAT:
        raise Zip321Error("amount out of range")
    whole, frac = divmod(zat, 100_000_000)
    return str(whole) if frac == 0 else f"{whole}.{frac:08d}".rstrip("0")


def str_to_zat(s: str) -> int:
    if not _AMOUNT_RE.match(s):
        raise Zip321Error(f"invalid amount '{s}'")
    whole, _, frac = s.partition(".")
    zat = int(whole) * 100_000_000 + int(frac.ljust(8, "0") or 0)
    if zat > MAX_ZAT:
        raise Zip321Error("amount exceeds 21,000,000 ZEC")
    return zat


def memo_to_b64(memo: bytes) -> str:
    if len(memo) > MEMO_BYTES:
        raise Zip321Error("memo longer than 512 bytes")
    return base64.urlsafe_b64encode(memo).decode().rstrip("=")


def b64_to_bytes(s: str, what: str) -> bytes:
    if not _B64URL_RE.match(s):
        raise Zip321Error(f"{what} is not base64url (no padding, no + / =)")
    if len(s) % 4 == 1:
        raise Zip321Error(f"{what} has an impossible base64url length")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _qenc(text: str) -> str:
    return urllib.parse.quote(text, safe="")


# ------------------------------------------------------------------ build


def build(payments: list[Payment], network: str | None = None) -> str:
    """Build a canonical ZIP-321 URI. The first payment goes in the URI path."""
    if not payments:
        raise Zip321Error("no payments")
    params: list[str] = []
    head = ""
    for i, p in enumerate(payments):
        info = _check_address(p.address, network)
        if p.memo is not None and not info.can_receive_memo:
            raise Zip321Error("a memo can only be sent to a shielded address")
        sfx = "" if i == 0 else f".{i}"
        if i == 0:
            head = p.address
        else:
            params.append(f"address{sfx}={p.address}")
        if p.amount_zat is not None:
            params.append(f"amount{sfx}={zat_to_str(p.amount_zat)}")
        if p.memo is not None:
            params.append(f"memo{sfx}={memo_to_b64(p.memo)}")
        if p.label:
            params.append(f"label{sfx}={_qenc(p.label)}")
        if p.message:
            params.append(f"message{sfx}={_qenc(p.message)}")
    return f"zcash:{head}" + (("?" + "&".join(params)) if params else "")


# ------------------------------------------------------------------ parse


def _check_address(address: str, network: str | None):
    try:
        info = parse_address(address)
    except AddressError as exc:
        raise Zip321Error(f"invalid address: {exc}") from None
    if network and not info.matches_network(network):
        raise Zip321Error(f"address is for {info.network}, expected {network}")
    return info


def parse(uri: str, network: str | None = None) -> list[Payment]:
    """Parse and validate a ZIP-321 URI; returns payments ordered by index."""
    if not uri.startswith("zcash:"):
        raise Zip321Error("URI must start with 'zcash:'")
    rest = uri[len("zcash:") :]
    if rest.startswith("//"):
        raise Zip321Error("ZIP-321 URIs have no '//' authority part")
    path, sep, query = rest.partition("?")
    if path and not path.isalnum():
        raise Zip321Error("address in the URI path must be alphanumeric (no percent-encoding)")
    if sep and not query:
        raise Zip321Error("empty query")

    fields: dict[int, dict[str, str]] = {}
    seen: set[tuple[str, int]] = set()
    if path:
        fields.setdefault(0, {})["address"] = path
        seen.add(("address", 0))
    for part in query.split("&") if query else []:
        if part == "":
            continue  # the grammar allows empty params
        name_idx, eq, value = part.partition("=")
        m = _PARAM_RE.match(name_idx)
        if not m:
            raise Zip321Error(f"invalid parameter name '{name_idx}'")
        name, idx = m.group(1), int(m.group(2) or 0)
        if (name, idx) in seen:
            raise Zip321Error(f"duplicate parameter '{name_idx}'")
        seen.add((name, idx))
        if name == "address":
            if not value.isalnum():
                raise Zip321Error("address must be alphanumeric")
        elif name == "amount":
            str_to_zat(value)
        elif name in ("memo", "req-asset"):
            if not _B64URL_RE.match(value):
                raise Zip321Error(f"{name} is not base64url")
        elif not _QCHAR_RE.match(value):
            raise Zip321Error(f"invalid characters in '{name_idx}'")
        if name.startswith("req-") and name not in _KNOWN:
            raise Zip321Error(f"unsupported required parameter '{name}'")
        if not eq and name in _KNOWN:
            raise Zip321Error(f"parameter '{name}' needs a value")
        fields.setdefault(idx, {})[name] = value

    if not fields:
        raise Zip321Error("no payment in URI")
    payments = []
    for idx in sorted(fields):
        f = fields[idx]
        if "address" not in f:
            raise Zip321Error(f"parameters at index {idx or '(none)'} have no address")
        info = _check_address(f["address"], network)
        if "amount" in f and "req-asset" in f:
            raise Zip321Error("amount and req-asset cannot be used together")
        p = Payment(address=f["address"])
        if "amount" in f:
            p.amount_zat = str_to_zat(f["amount"])
        if "memo" in f:
            if not info.can_receive_memo:
                raise Zip321Error("memo sent to a transparent-only address")
            p.memo = b64_to_bytes(f["memo"], "memo")
            if len(p.memo) > MEMO_BYTES:
                raise Zip321Error("memo longer than 512 bytes")
        if "req-asset" in f:
            if info.kind != "unified" or "orchard" not in info.receivers:
                raise Zip321Error("req-asset needs a Unified Address with an Orchard receiver")
            p.asset = b64_to_bytes(f["req-asset"], "req-asset")
        if "label" in f:
            p.label = urllib.parse.unquote(f["label"])
        if "message" in f:
            p.message = urllib.parse.unquote(f["message"])
        p.other = {k: urllib.parse.unquote(v) for k, v in f.items() if k not in _KNOWN}
        payments.append(p)
    return payments


def memo_text(memo: bytes | None) -> str | None:
    """ZIP 302: a memo is text if it decodes as UTF-8 after stripping zero padding."""
    if memo is None:
        return None
    raw = memo.rstrip(b"\x00")
    if raw and raw[0] >= 0xF5:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
