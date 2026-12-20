import json
import tempfile
import time
import unittest

from zechook.gateway import Gateway
from zechook.node import FakeNode
from zechook.store import Store
from zechook.webhooks import Dispatcher, SignatureError, sign, verify
from tests.helpers import Clock, Receiver


class SignatureTest(unittest.TestCase):
    def test_sign_verify(self):
        body = b'{"id":"evt_1","type":"invoice.paid"}'
        header = sign("whsec_x", body)
        self.assertEqual(verify("whsec_x", header, body)["type"], "invoice.paid")

    def test_tampered_body_rejected(self):
        header = sign("whsec_x", b'{"amount_zat":1}')
        with self.assertRaises(SignatureError):
            verify("whsec_x", header, b'{"amount_zat":100000000}')

    def test_wrong_secret_rejected(self):
        header = sign("whsec_x", b"{}")
        with self.assertRaises(SignatureError):
            verify("whsec_y", header, b"{}")

    def test_old_signature_rejected(self):
        header = sign("whsec_x", b"{}", timestamp=int(time.time()) - 3600)
        with self.assertRaises(SignatureError):
            verify("whsec_x", header, b"{}")

    def test_malformed_header(self):
        with self.assertRaises(SignatureError):
            verify("whsec_x", "garbage", b"{}")


class DispatcherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(f"{self.tmp.name}/t.db")
        _, self.secret = self.store.initialize()
        self.clock = Clock(time.time())

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_delivery_signed_and_retried(self):
        rx = Receiver(fail_first=2)
        try:
            self.store.add_endpoint(rx.url)
            gw = Gateway(self.store, FakeNode(), clock=self.clock)
            gw.create_invoice(100_000)
            d = Dispatcher(self.store, clock=self.clock)
            self.assertEqual(d.run_once()[0]["result"], "retry in 2s")
            self.assertEqual(d.run_once(), [])  # not due yet
            self.clock.t += 2
            self.assertEqual(d.run_once()[0]["result"], "retry in 5s")
            self.clock.t += 5
            self.assertEqual(d.run_once()[0]["result"], "delivered")
            headers, body = rx.requests[-1]
            event = verify(self.secret, headers["Zechook-Signature"], body)
            self.assertEqual(event["type"], "invoice.created")
            self.assertEqual(headers["Zechook-Event-Id"], event["id"])
            # The same event id on every attempt, so receivers can deduplicate.
            self.assertEqual({json.loads(b)["id"] for _, b in rx.requests}, {event["id"]})
        finally:
            rx.close()

    def test_gives_up_after_all_retries(self):
        self.store.add_endpoint("http://127.0.0.1:9/unreachable")
        Gateway(self.store, FakeNode(), clock=self.clock).create_invoice(100_000)
        d = Dispatcher(self.store, timeout=1, clock=self.clock)
        results = []
        for _ in range(10):
            results += [a["result"] for a in d.run_once()]
            self.clock.t += 4000
        self.assertEqual(results[-1], "failed")
        self.assertEqual(len(results), 8)


if __name__ == "__main__":
    unittest.main()
