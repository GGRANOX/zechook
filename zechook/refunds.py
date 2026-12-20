"""Private refunds through the encrypted memo.

A shielded Zcash payment has no visible sender address, so a shop that must
refund (late payment, expired invoice with a partial payment, overpayment)
has nowhere to send the money. ZecHook solves this with a memo convention:

    ZecHook inv_<id>: <description>
    refund:<shielded address of the customer>

The payment page lets the customer add their own shielded address; it goes
into the ZIP-321 memo, so it travels *inside the encrypted payment* and is
readable only by the shop's wallet. When a refund is due, the webhook event
carries a ready ZIP-321 refund request (address, amount, memo) that the shop
opens in its own wallet. ZecHook itself still never spends.
"""

from __future__ import annotations

import re

from . import zip321
from .encoding import AddressError, parse_address

TAG = "refund:"
_TAG_RE = re.compile(r"(?:^|\s)refund:([A-Za-z0-9]+)")


class RefundAddressError(ValueError):
    pass


def check_refund_address(address: str, network: str) -> str:
    """A refund address must be shielded (so the refund is private too) and on the right network."""
    try:
        info = parse_address(address.strip())
    except AddressError as exc:
        raise RefundAddressError(f"invalid refund address: {exc}") from None
    if not info.shielded:
        raise RefundAddressError("refund address must be shielded (Unified with Orchard/Sapling, or Sapling)")
    if not info.matches_network(network):
        raise RefundAddressError(f"refund address is for {info.network}, this shop runs on {network}")
    return info.address


def build_memo(invoice_id: str, description: str = "", refund_address: str | None = None) -> bytes:
    tail = f"\n{TAG}{refund_address}" if refund_address else ""
    head = f"ZecHook {invoice_id}"
    room = zip321.MEMO_BYTES - len(head.encode()) - len(tail.encode()) - 2
    desc = description.encode()[: max(0, room)].decode("utf-8", "ignore")
    memo = (head + (f": {desc}" if desc else "") + tail).encode()
    assert len(memo) <= zip321.MEMO_BYTES
    return memo


def extract(memo: str | None, network: str) -> str | None:
    """Return the valid refund address in a memo, or None (invalid ones are ignored)."""
    if not memo:
        return None
    m = _TAG_RE.search(memo)
    if not m:
        return None
    try:
        return check_refund_address(m.group(1), network)
    except RefundAddressError:
        return None


def refund_details(invoice_id: str, amount_zat: int, address: str | None, reason: str) -> dict:
    """The `refund` object put into webhook events."""
    if address is None:
        return {
            "reason": reason,
            "amount_zat": amount_zat,
            "amount": zip321.zat_to_str(amount_zat),
            "address": None,
            "note": "the customer left no refund address; shielded payments have no visible sender",
        }
    uri = zip321.build([zip321.Payment(address, amount_zat, memo=f"Refund for {invoice_id} ({reason})".encode())])
    return {
        "reason": reason,
        "amount_zat": amount_zat,
        "amount": zip321.zat_to_str(amount_zat),
        "address": address,
        "refund_uri": uri,
    }
