import tempfile
import unittest

from zechook.gateway import Gateway
from zechook.node import FakeNode
from zechook.store import Store
from tests.helpers import Clock

ZEC = 100_000_000


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.tmp.name}/t.db")
        self.store.initialize()
        self.node = FakeNode()
        self.clock = Clock()
        self.gw = Gateway(self.store, self.node, confirmations=3, clock=self.clock)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def types(self):
        return [e["type"] for e in self.store.events()]

    def status(self, inv):
        return self.store.get_invoice(inv.id).status

    def test_each_invoice_gets_its_own_address(self):
        a = self.gw.create_invoice(ZEC // 10)
        b = self.gw.create_invoice(ZEC // 10)
        self.assertNotEqual(a.address, b.address)
        self.assertNotEqual(a.diversifier_index, b.diversifier_index)
        self.assertTrue(self.gw.payment_uri(a).startswith(f"zcash:{a.address}?amount=0.1&memo="))

    def test_full_payment_waits_for_confirmations(self):
        inv = self.gw.create_invoice(ZEC // 8, "coffee", metadata={"order": "42"})
        self.node.pay(inv.address, ZEC // 8, memo="hi")
        self.gw.poll()
        self.assertEqual(self.status(inv), "confirming")
        self.node.mine(1)
        self.gw.poll()
        self.assertEqual(self.status(inv), "confirming")
        self.node.mine(1)
        self.gw.poll()
        self.assertEqual(self.status(inv), "paid")
        self.assertEqual(self.types(), ["invoice.created", "payment.detected", "invoice.confirming", "invoice.paid"])
        paid = self.store.events()[-1]["data"]
        self.assertEqual(paid["metadata"], {"order": "42"})
        self.assertEqual(paid["overpaid_zat"], 0)
        self.gw.poll()  # idempotent: no duplicate events
        self.assertEqual(len(self.store.events()), 4)

    def test_underpay_then_top_up(self):
        inv = self.gw.create_invoice(ZEC)
        self.node.pay(inv.address, ZEC // 4)
        self.gw.poll()
        self.assertEqual(self.status(inv), "partially_paid")
        self.assertEqual(self.store.events()[-1]["data"]["missing_zat"], 3 * ZEC // 4)
        self.node.pay(inv.address, 3 * ZEC // 4)
        self.node.mine(3)
        self.gw.poll()
        self.assertEqual(self.status(inv), "paid")

    def test_overpay_is_reported(self):
        inv = self.gw.create_invoice(ZEC)
        self.node.pay(inv.address, ZEC + 5000)
        self.node.mine(3)
        self.gw.poll()
        self.assertEqual(self.store.events()[-1]["data"]["overpaid_zat"], 5000)

    def test_expiry_and_late_payment(self):
        inv = self.gw.create_invoice(ZEC, ttl=600)
        self.node.pay(inv.address, ZEC // 2)
        self.gw.poll()
        self.clock.t += 601
        self.gw.poll()
        self.assertEqual(self.status(inv), "expired")
        self.assertEqual(self.store.events()[-1]["data"]["refund_zat"], ZEC // 2)
        self.node.pay(inv.address, ZEC // 2)
        self.node.mine(3)
        self.gw.poll()
        self.assertEqual(self.status(inv), "expired")
        self.assertEqual(self.types()[-1], "payment.late")

    def test_paid_before_expiry_but_confirmed_after_still_counts(self):
        inv = self.gw.create_invoice(ZEC, ttl=600)
        self.node.pay(inv.address, ZEC)
        self.gw.poll()
        self.clock.t += 900
        self.node.mine(3)
        self.gw.poll()
        self.assertEqual(self.status(inv), "paid")

    def test_reorg_reverts_unconfirmed_payment(self):
        inv = self.gw.create_invoice(ZEC)
        txid = self.node.pay(inv.address, ZEC)
        self.gw.poll()
        self.assertEqual(self.status(inv), "confirming")
        self.node.reorg_out(txid)
        self.gw.poll()
        self.gw.poll()
        self.assertNotIn("payment.reorged", self.types())  # still within the grace polls
        self.gw.poll()
        self.assertEqual(self.status(inv), "open")
        self.assertIn("payment.reorged", self.types())

    def test_payment_missing_for_one_poll_is_not_a_reorg(self):
        inv = self.gw.create_invoice(ZEC)
        self.node.pay(inv.address, ZEC)
        self.gw.poll()
        saved, self.node.outputs = self.node.outputs, []
        self.gw.poll()
        self.node.outputs = saved
        self.node.mine(3)
        self.gw.poll()
        self.assertEqual(self.status(inv), "paid")
        self.assertEqual(self.types().count("payment.detected"), 1)
        self.assertNotIn("payment.reorged", self.types())

    def test_payment_to_other_addresses_is_ignored(self):
        inv = self.gw.create_invoice(ZEC)
        self.node.pay(self.node.new_address(0), ZEC)
        self.node.mine(3)
        self.gw.poll()
        self.assertEqual(self.status(inv), "open")

    def test_address_that_already_received_funds_is_skipped(self):
        # Simulate a reset database on an old wallet: index 1000 was paid before.
        self.node.pay(self.node.new_address(1000), ZEC)
        inv = self.gw.create_invoice(ZEC)
        self.assertEqual(inv.diversifier_index, 1001)

    def test_validation(self):
        for kwargs in ({"amount_zat": 0}, {"amount_zat": ZEC, "ttl": 5}, {"amount_zat": ZEC, "description": "x" * 201}):
            with self.assertRaises(ValueError):
                self.gw.create_invoice(**kwargs)


if __name__ == "__main__":
    unittest.main()
