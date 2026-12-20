"""Invoice creation and the payment watcher (the state machine).

Invoice statuses:

* ``open``            created, nothing received yet
* ``partially_paid``  some ZEC arrived, less than the amount
* ``confirming``      the full amount arrived, waiting for enough confirmations
* ``paid``            the full amount has the required confirmations (final)
* ``expired``         the payment window closed before the full amount arrived

Webhook events: ``invoice.created``, ``payment.detected``,
``invoice.partially_paid``, ``invoice.paid``, ``invoice.expired``,
``payment.late`` (money arrived after expiry, refund it), ``payment.reorged``
(a seen payment disappeared from the chain).
"""

from __future__ import annotations

import logging
import secrets
import time

from . import refunds, zip321
from .encoding import parse_address, short
from .node import Node
from .store import OPEN_STATUSES, Invoice, Store

log = logging.getLogger("zechook")

MAX_DESCRIPTION = 200


class Gateway:
    def __init__(self, store: Store, node: Node, confirmations: int = 3, clock=time.time, reorg_polls: int = 3):
        self.store = store
        self.node = node
        self.confirmations = confirmations
        self.clock = clock
        # zcashd can drop a payment from its list for a moment (e.g. while a mempool
        # transaction is being mined), so a payment counts as reorged only after it is
        # missing from this many polls in a row.
        self.reorg_polls = reorg_polls
        self._missing: dict[tuple[str, int], int] = {}

    # ------------------------------------------------------------ invoices

    def create_invoice(self, amount_zat: int, description: str = "", ttl: int = 900, metadata: dict | None = None) -> Invoice:
        if not 0 < amount_zat <= zip321.MAX_ZAT:
            raise ValueError("amount must be positive")
        if len(description) > MAX_DESCRIPTION:
            raise ValueError("description too long")
        if not 60 <= ttl <= 7 * 86400:
            raise ValueError("ttl must be between 60 seconds and 7 days")
        # Never hand out an address that already received money (e.g. the database was
        # reset but the wallet was not): skip forward to a fresh diversifier index.
        used = {o.address for o in self.node.received_outputs()} | set(self.store.invoice_by_address())
        for _ in range(1000):
            idx = self.store.take_diversifier_index()
            address = self.node.new_address(idx)
            if address not in used:
                break
            log.warning("diversifier index %d already used, skipping", idx)
        else:
            raise RuntimeError("could not find an unused address")
        info = parse_address(address)
        if info.kind != "unified" or "orchard" not in info.receivers:
            raise RuntimeError("the node did not return an Orchard address")
        now = self.clock()
        inv = Invoice(
            id="inv_" + secrets.token_urlsafe(12),
            diversifier_index=idx,
            address=address,
            amount_zat=amount_zat,
            description=description,
            metadata=metadata or {},
            created_at=now,
            expires_at=now + ttl,
            created_height=self.node.height(),
            status="open",
            seen_zat=0,
            confirmed_zat=0,
            paid_at=None,
        )
        self.store.add_invoice(inv)
        self.store.add_event("invoice.created", inv.id, self.public_invoice(inv), now=now)
        log.info("invoice %s created: %s ZEC to %s", inv.id, zip321.zat_to_str(amount_zat), short(address))
        return inv

    def payment_uri(self, inv: Invoice, refund_address: str | None = None) -> str:
        """ZIP-321 request for the invoice. With a refund address, it goes into the encrypted memo."""
        if refund_address is not None:
            refund_address = refunds.check_refund_address(refund_address, self.node.network)
        memo = refunds.build_memo(inv.id, inv.description, refund_address)
        return zip321.build(
            [zip321.Payment(address=inv.address, amount_zat=inv.amount_zat, memo=memo,
                            message=inv.description or None)]
        )

    def refund_address(self, invoice_id: str) -> str | None:
        """Newest valid refund address found in the invoice's payment memos."""
        for p in reversed(self.store.payments_for(invoice_id)):
            addr = refunds.extract(p["memo"], self.node.network)
            if addr:
                return addr
        return None

    def public_invoice(self, inv: Invoice) -> dict:
        return {
            "id": inv.id,
            "status": inv.status,
            "amount": zip321.zat_to_str(inv.amount_zat),
            "amount_zat": inv.amount_zat,
            "received_zat": inv.seen_zat,
            "confirmed_zat": inv.confirmed_zat,
            "address": inv.address,
            "payment_uri": self.payment_uri(inv),
            "description": inv.description,
            "metadata": inv.metadata,
            "created_at": round(inv.created_at, 3),
            "expires_at": round(inv.expires_at, 3),
            "required_confirmations": self.confirmations,
            "paid_at": inv.paid_at,
        }

    # ------------------------------------------------------------ watcher

    def poll(self) -> list[dict]:
        """Read the wallet once and advance every invoice. Returns the new events."""
        now = self.clock()
        outputs = self.node.received_outputs()
        by_address = self.store.invoice_by_address()
        new_events: list[dict] = []
        emit = lambda t, inv, **data: new_events.append(  # noqa: E731
            self.store.add_event(t, inv.id, {"invoice_id": inv.id, "metadata": inv.metadata, **data}, now=now)
        )

        present: dict[str, set[tuple[str, int]]] = {}
        for out in outputs:
            inv = by_address.get(out.address)
            if inv is None:
                continue  # not an invoice address (e.g. the account's default address)
            present.setdefault(inv.id, set()).add((out.txid, out.outindex))
            late = inv.status == "expired"
            is_new = self.store.upsert_payment(
                txid=out.txid, outindex=out.outindex, invoice_id=inv.id, amount_zat=out.amount_zat,
                memo=out.memo, height=out.height, confirmations=out.confirmations,
                first_seen_at=now, late=late,
            )
            if is_new:
                payment = {"txid": out.txid, "amount_zat": out.amount_zat,
                           "amount": zip321.zat_to_str(out.amount_zat), "confirmations": out.confirmations}
                if late:
                    emit("payment.late", inv, payment=payment, note="received after the invoice expired; refund it",
                         refund=refunds.refund_details(inv.id, out.amount_zat, self.refund_address(inv.id),
                                                       "late payment"))
                else:
                    emit("payment.detected", inv, payment=payment)

        for inv in by_address.values():
            # Payments that were seen before but are no longer in the wallet: chain reorg.
            for p in self.store.payments_for(inv.id):
                key = (p["txid"], p["outindex"])
                if key in present.get(inv.id, set()):
                    self._missing.pop(key, None)
                    continue
                self._missing[key] = self._missing.get(key, 0) + 1
                if self._missing[key] >= self.reorg_polls:
                    del self._missing[key]
                    self.store.mark_payment_gone(*key)
                    emit("payment.reorged", inv, payment={"txid": p["txid"], "amount_zat": p["amount_zat"]})
            self._advance(inv, now, emit)
        return new_events

    def _advance(self, inv: Invoice, now: float, emit) -> None:
        payments = [p for p in self.store.payments_for(inv.id) if not p["late"]]
        seen = sum(p["amount_zat"] for p in payments)
        confirmed = sum(p["amount_zat"] for p in payments if p["confirmations"] >= self.confirmations)
        status = inv.status
        if status == "paid" or (status == "expired" and seen == inv.seen_zat):
            return
        new = status
        if confirmed >= inv.amount_zat:
            new = "paid"
        elif seen >= inv.amount_zat:
            new = "confirming"
        elif now >= inv.expires_at:
            new = "expired"
        elif seen > 0:
            new = "partially_paid"
        elif status in OPEN_STATUSES:
            new = "open"  # e.g. a reorg removed the only payment
        fields = {"seen_zat": seen, "confirmed_zat": confirmed}
        if new != status:
            fields["status"] = new
        if new == "paid":
            fields["paid_at"] = now
        changed_amount = seen != inv.seen_zat
        self.store.update_invoice(inv.id, **fields)
        if new == status and not changed_amount:
            return
        data = {
            "status": new,
            "amount_zat": inv.amount_zat,
            "received_zat": seen,
            "confirmed_zat": confirmed,
        }
        if new == "paid":
            data["overpaid_zat"] = max(0, confirmed - inv.amount_zat)
            data["txids"] = [p["txid"] for p in payments]
            if data["overpaid_zat"]:
                data["refund"] = refunds.refund_details(inv.id, data["overpaid_zat"], self.refund_address(inv.id),
                                                        "overpayment")
            emit("invoice.paid", inv, **data)
            log.info("invoice %s PAID (%s confirmations)", inv.id, self.confirmations)
        elif new == "expired" and status != "expired":
            data["refund_zat"] = seen
            if seen:
                data["refund"] = refunds.refund_details(inv.id, seen, self.refund_address(inv.id),
                                                        "invoice expired before full payment")
            emit("invoice.expired", inv, **data)
        elif new == "partially_paid" and changed_amount:
            data["missing_zat"] = inv.amount_zat - seen
            emit("invoice.partially_paid", inv, **data)
        elif new == "confirming" and status != "confirming":
            emit("invoice.confirming", inv, **data)
