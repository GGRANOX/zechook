import tempfile
import unittest

from zechook import refunds, zip321
from zechook.encoding import encode_unified
from zechook.gateway import Gateway
from zechook.node import FakeNode
from zechook.store import Store
from tests.helpers import Clock

ZEC = 100_000_000
CUSTOMER = encode_unified("uregtest", [(3, bytes(range(43)))])
MAINNET = encode_unified("u", [(3, bytes(range(43)))])
T_ADDR = "tmEZhbWHTpdKMw5it8YDspUXSMGQyFwovpU"


class MemoTest(unittest.TestCase):
    def test_memo_roundtrip(self):
        memo = refunds.build_memo("inv_x", "Latte", CUSTOMER).decode()
        self.assertEqual(memo, f"ZecHook inv_x: Latte\nrefund:{CUSTOMER}")
        self.assertEqual(refunds.extract(memo, "regtest"), CUSTOMER)

    def test_long_description_is_cut_to_fit_512_bytes(self):
        memo = refunds.build_memo("inv_x", "й" * 400, CUSTOMER)
        self.assertLessEqual(len(memo), 512)
        self.assertEqual(refunds.extract(memo.decode(), "regtest"), CUSTOMER)

    def test_invalid_refund_addresses_are_ignored(self):
        self.assertIsNone(refunds.extract(f"refund:{T_ADDR}", "regtest"))  # transparent: not private
        self.assertIsNone(refunds.extract(f"refund:{MAINNET}", "regtest"))  # wrong network
        self.assertIsNone(refunds.extract("refund:uregtest1garbage", "regtest"))
        self.assertIsNone(refunds.extract("thanks!", "regtest"))
        with self.assertRaises(refunds.RefundAddressError):
            refunds.check_refund_address(T_ADDR, "regtest")

    def test_refund_uri_is_valid_zip321(self):
        d = refunds.refund_details("inv_x", 3_000_000, CUSTOMER, "late payment")
        p = zip321.parse(d["refund_uri"], network="regtest")[0]
        self.assertEqual((p.address, p.amount_zat), (CUSTOMER, 3_000_000))
        self.assertEqual(zip321.memo_text(p.memo), "Refund for inv_x (late payment)")


class GatewayRefundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.tmp.name}/t.db")
        self.store.initialize()
        self.node = FakeNode()
        self.clock = Clock()
        self.gw = Gateway(self.store, self.node, confirmations=1, clock=self.clock)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def memo_of(self, inv):
        uri = self.gw.payment_uri(inv, CUSTOMER)
        return zip321.memo_text(zip321.parse(uri)[0].memo)

    def last(self, type_):
        return [e for e in self.store.events() if e["type"] == type_][-1]["data"]

    def test_late_payment_carries_refund_request(self):
        inv = self.gw.create_invoice(ZEC, ttl=60)
        self.clock.t += 61
        self.gw.poll()
        self.node.pay(inv.address, ZEC, memo=self.memo_of(inv))
        self.gw.poll()
        refund = self.last("payment.late")["refund"]
        self.assertEqual((refund["address"], refund["amount_zat"]), (CUSTOMER, ZEC))
        self.assertTrue(refund["refund_uri"].startswith(f"zcash:{CUSTOMER}?amount=1&memo="))

    def test_overpayment_refund(self):
        inv = self.gw.create_invoice(ZEC)
        self.node.pay(inv.address, ZEC + 2500, memo=self.memo_of(inv))
        self.gw.poll()
        refund = self.last("invoice.paid")["refund"]
        self.assertEqual((refund["amount_zat"], refund["reason"]), (2500, "overpayment"))

    def test_expired_partial_without_refund_address(self):
        inv = self.gw.create_invoice(ZEC, ttl=60)
        self.node.pay(inv.address, ZEC // 2, memo="no address here")
        self.gw.poll()
        self.clock.t += 61
        self.gw.poll()
        refund = self.last("invoice.expired")["refund"]
        self.assertIsNone(refund["address"])
        self.assertEqual(refund["amount_zat"], ZEC // 2)

    def test_payment_uri_rejects_bad_refund_address(self):
        inv = self.gw.create_invoice(ZEC)
        with self.assertRaises(refunds.RefundAddressError):
            self.gw.payment_uri(inv, T_ADDR)


if __name__ == "__main__":
    unittest.main()
