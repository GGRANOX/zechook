"""Zcash address decoding and validation, standard library only.

Covers what a payment gateway needs to check before it puts an address in a
payment request or accepts one from a ZIP-321 URI:

* transparent P2PKH / P2SH addresses (Base58Check),
* Sapling addresses (Bech32),
* TEX addresses (ZIP 320, Bech32m),
* Unified Addresses (ZIP 316, Bech32m + F4Jumble), including the list of
  receivers inside them (Orchard, Sapling, transparent),
* Sprout addresses are recognised only to be rejected.

Every checksum is verified, so a typo in an address is caught here instead of
in a wallet.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

# --------------------------------------------------------------------- bech32

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32_CONST = 1
_BECH32M_CONST = 0x2BC830A3


def _polymod(values: list[int]) -> int:
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((b >> i) & 1) else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def bech32_decode(s: str) -> tuple[str, list[int], str]:
    """Decode Bech32 or Bech32m with no length limit. Returns (hrp, data5, variant)."""
    if s.lower() != s and s.upper() != s:
        raise ValueError("mixed case")
    s = s.lower()
    pos = s.rfind("1")
    if pos < 1 or pos + 7 > len(s):
        raise ValueError("no separator")
    hrp, data = s[:pos], s[pos + 1 :]
    if any(ord(c) < 33 or ord(c) > 126 for c in hrp):
        raise ValueError("bad hrp")
    try:
        values = [_CHARSET.index(c) for c in data]
    except ValueError:
        raise ValueError("invalid character") from None
    const = _polymod(_hrp_expand(hrp) + values)
    if const == _BECH32_CONST:
        variant = "bech32"
    elif const == _BECH32M_CONST:
        variant = "bech32m"
    else:
        raise ValueError("bad checksum")
    return hrp, values[:-6], variant


def bech32_encode(hrp: str, data5: list[int], variant: str = "bech32m") -> str:
    const = _BECH32M_CONST if variant == "bech32m" else _BECH32_CONST
    pm = _polymod(_hrp_expand(hrp) + data5 + [0] * 6) ^ const
    checksum = [(pm >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_CHARSET[d] for d in data5 + checksum)


def convertbits(data, frombits: int, tobits: int, pad: bool) -> list[int]:
    acc = bits = 0
    out = []
    maxv = (1 << tobits) - 1
    for value in data:
        if value < 0 or value >> frombits:
            raise ValueError("bad value")
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            out.append((acc >> bits) & maxv)
    if pad:
        if bits:
            out.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        raise ValueError("bad padding")
    return out


# --------------------------------------------------------------------- base58

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def base58check_decode(s: str) -> bytes:
    n = 0
    for c in s:
        i = _B58.find(c)
        if i < 0:
            raise ValueError("invalid base58 character")
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    raw = b"\x00" * (len(s) - len(s.lstrip("1"))) + raw
    if len(raw) < 5:
        raise ValueError("too short")
    payload, check = raw[:-4], raw[-4:]
    if hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4] != check:
        raise ValueError("bad base58 checksum")
    return payload


# ------------------------------------------------------------------ F4Jumble


def _blake2b(data: bytes, size: int, person: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=size, person=person).digest()


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def _f4_h(i: int, u: bytes, length: int) -> bytes:
    return _blake2b(u, length, b"UA_F4Jumble_H" + bytes([i, 0, 0]))


def _f4_g(i: int, u: bytes, length: int) -> bytes:
    out = b""
    j = 0
    while len(out) < length:
        out += _blake2b(u, 64, b"UA_F4Jumble_G" + bytes([i]) + j.to_bytes(2, "little"))
        j += 1
    return out[:length]


def _split(m: bytes) -> tuple[int, int]:
    if not 48 <= len(m) <= 4194368:
        raise ValueError("bad F4Jumble length")
    left = min(64, len(m) // 2)
    return left, len(m) - left


def f4jumble(m: bytes) -> bytes:
    left, right = _split(m)
    a, b = m[:left], m[left:]
    x = _xor(b, _f4_g(0, a, right))
    y = _xor(a, _f4_h(0, x, left))
    d = _xor(x, _f4_g(1, y, right))
    c = _xor(y, _f4_h(1, d, left))
    return c + d


def f4jumble_inv(m: bytes) -> bytes:
    left, right = _split(m)
    c, d = m[:left], m[left:]
    y = _xor(c, _f4_h(1, d, left))
    x = _xor(d, _f4_g(1, y, right))
    a = _xor(y, _f4_h(0, x, left))
    b = _xor(x, _f4_g(0, a, right))
    return a + b


# ------------------------------------------------------------------ addresses

RECEIVER_NAMES = {0x00: "p2pkh", 0x01: "p2sh", 0x02: "sapling", 0x03: "orchard"}

_T_PREFIXES = {
    b"\x1c\xb8": ("main", "p2pkh"),
    b"\x1c\xbd": ("main", "p2sh"),
    b"\x1d\x25": ("test", "p2pkh"),  # testnet and regtest share these
    b"\x1c\xba": ("test", "p2sh"),
}
_SAPLING_HRP = {"zs": "main", "ztestsapling": "test", "zregtestsapling": "regtest"}
_UA_HRP = {"u": "main", "utest": "test", "uregtest": "regtest"}
_TEX_HRP = {"tex": "main", "textest": "test", "texregtest": "regtest"}


class AddressError(ValueError):
    pass


@dataclass(frozen=True)
class AddressInfo:
    address: str
    kind: str  # "transparent" | "sapling" | "unified" | "tex"
    network: str  # "main" | "test" | "regtest" ("test" for transparent covers regtest too)
    receivers: tuple[str, ...] = field(default=())

    @property
    def shielded(self) -> bool:
        return self.kind == "sapling" or (
            self.kind == "unified" and any(r in ("orchard", "sapling") for r in self.receivers)
        )

    @property
    def can_receive_memo(self) -> bool:
        return self.shielded

    def matches_network(self, network: str) -> bool:
        if self.kind == "transparent" and self.network == "test":
            return network in ("test", "regtest")
        return self.network == network


def _read_compact_size(buf: bytes, i: int) -> tuple[int, int]:
    first = buf[i]
    if first < 253:
        return first, i + 1
    size = {253: 2, 254: 4, 255: 8}[first]
    return int.from_bytes(buf[i + 1 : i + 1 + size], "little"), i + 1 + size


def _decode_unified(hrp: str, data5: list[int]) -> tuple[str, ...]:
    raw = bytes(convertbits(data5, 5, 8, False))
    m = f4jumble_inv(raw)
    padding = hrp.encode().ljust(16, b"\x00")
    if m[-16:] != padding:
        raise AddressError("unified address padding does not match its prefix")
    body = m[:-16]
    receivers = []
    i = 0
    last = -1
    while i < len(body):
        typecode, i = _read_compact_size(body, i)
        length, i = _read_compact_size(body, i)
        if i + length > len(body):
            raise AddressError("truncated receiver")
        if typecode <= last:
            raise AddressError("receivers out of order")
        last = typecode
        expected = {0x00: 20, 0x01: 20, 0x02: 43, 0x03: 43}.get(typecode)
        if expected is not None and length != expected:
            raise AddressError("bad receiver length")
        receivers.append(RECEIVER_NAMES.get(typecode, f"unknown-{typecode}"))
        i += length
    known = [r for r in receivers if not r.startswith("unknown")]
    if not known:
        raise AddressError("unified address has no known receiver")
    if all(r in ("p2pkh", "p2sh") for r in known):
        raise AddressError("unified address must not contain only a transparent receiver")
    return tuple(receivers)


def parse_address(address: str) -> AddressInfo:
    """Decode and fully validate a Zcash address; raises AddressError."""
    if not address or not address.isalnum():
        raise AddressError("address must be non-empty and alphanumeric")
    lower = address.lower()
    if lower.startswith(("zc", "zt")) and not lower.startswith("ztestsapling"):
        raise AddressError("Sprout addresses are not supported")
    if address[0] == "t" and not lower.startswith("tex"):
        try:
            payload = base58check_decode(address)
        except ValueError as exc:
            raise AddressError(f"transparent address: {exc}") from None
        if len(payload) != 22 or payload[:2] not in _T_PREFIXES:
            raise AddressError("unknown transparent address prefix")
        network, kind = _T_PREFIXES[payload[:2]]
        return AddressInfo(address, "transparent", network, (kind,))
    try:
        hrp, data5, variant = bech32_decode(address)
    except ValueError as exc:
        raise AddressError(f"not a valid Zcash address: {exc}") from None
    if hrp in _SAPLING_HRP:
        if variant != "bech32":
            raise AddressError("Sapling addresses use Bech32, not Bech32m")
        if len(convertbits(data5, 5, 8, False)) != 43:
            raise AddressError("bad Sapling address length")
        return AddressInfo(address.lower(), "sapling", _SAPLING_HRP[hrp], ("sapling",))
    if hrp in _UA_HRP:
        if variant != "bech32m":
            raise AddressError("Unified Addresses use Bech32m")
        return AddressInfo(address.lower(), "unified", _UA_HRP[hrp], _decode_unified(hrp, data5))
    if hrp in _TEX_HRP:
        if variant != "bech32m" or len(convertbits(data5, 5, 8, False)) != 20:
            raise AddressError("bad TEX address")
        return AddressInfo(address.lower(), "tex", _TEX_HRP[hrp], ("p2pkh",))
    raise AddressError(f"unknown address prefix '{hrp}'")


def encode_unified(hrp: str, receivers: list[tuple[int, bytes]]) -> str:
    """Build a Unified Address from (typecode, raw receiver) pairs. Used by tests."""
    body = b""
    for typecode, raw in sorted(receivers):
        body += bytes([typecode, len(raw)]) + raw
    m = body + hrp.encode().ljust(16, b"\x00")
    return bech32_encode(hrp, convertbits(f4jumble(m), 8, 5, True), "bech32m")


def short(address: str, keep: int = 10) -> str:
    """Redacted form for logs: first and last characters only."""
    return address if len(address) <= 2 * keep else f"{address[:keep]}…{address[-6:]}"
