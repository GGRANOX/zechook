import json
import tempfile
import unittest
import urllib.error
import urllib.request

from zechook.gateway import Gateway
from zechook.node import FakeNode
from zechook.rpc import ForbiddenMethod, ZcashRPC
from zechook.server import App, serve
from zechook.store import Store
from zechook.webhooks import Dispatcher

NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(f"{cls.tmp.name}/t.db")
        cls.key, _ = cls.store.initialize()
        cls.node = FakeNode()
        cls.app = App(cls.store, Gateway(cls.store, cls.node, confirmations=1), Dispatcher(cls.store), 0.05)
        cls.httpd = serve(cls.app, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        cls.httpd.shutdown()
        cls.store.close()
        cls.tmp.cleanup()

    def req(self, method, path, body=None, key=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        r = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                   headers=headers, method=method)
        try:
            with NOPROXY.open(r, timeout=5) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def test_api_requires_key(self):
        self.assertEqual(self.req("GET", "/v1/invoices")[0], 401)
        self.assertEqual(self.req("POST", "/v1/invoices", {"amount": "1"}, key="zk_wrong")[0], 401)

    def test_create_pay_and_status(self):
        code, body, _ = self.req("POST", "/v1/invoices", {"amount": "0.125", "description": "Latte",
                                                          "metadata": {"order": "A-1"}}, key=self.key)
        self.assertEqual(code, 201)
        inv = json.loads(body)
        self.assertEqual(inv["amount_zat"], 12_500_000)
        self.assertTrue(inv["payment_uri"].startswith("zcash:"))
        code, page, headers = self.req("GET", inv["pay_url"])
        self.assertEqual(code, 200)
        self.assertIn(b"<svg", page)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.node.pay(inv["address"], 12_500_000)
        import time

        for _ in range(50):
            st = json.loads(self.req("GET", inv["pay_url"] + "/status")[1])
            if st["status"] == "paid":
                break
            time.sleep(0.05)
        self.assertEqual(st["status"], "paid")
        detail = json.loads(self.req("GET", f"/v1/invoices/{inv['id']}", key=self.key)[1])
        self.assertEqual(len(detail["payments"]), 1)

    def test_bad_input(self):
        for body in ({"amount": "abc"}, {"amount": "-1"}, {"amount": "1", "ttl": 1}, {"amount": "1", "metadata": [1]}):
            self.assertEqual(self.req("POST", "/v1/invoices", body, key=self.key)[0], 400, body)

    def test_html_is_escaped(self):
        code, body, _ = self.req("POST", "/v1/invoices", {"amount": "1", "description": "<script>x</script>"},
                                 key=self.key)
        page = self.req("GET", json.loads(body)["pay_url"])[1]
        self.assertNotIn(b"<script>x</script>", page)

    def test_refund_address_goes_into_memo(self):
        from zechook import zip321
        from zechook.encoding import encode_unified

        refund = encode_unified("uregtest", [(3, bytes(range(43)))])
        code, body, _ = self.req("POST", "/v1/invoices", {"amount": "0.5"}, key=self.key)
        pay_url = json.loads(body)["pay_url"]
        code, body, _ = self.req("GET", f"{pay_url}/uri?refund={refund}")
        self.assertEqual(code, 200)
        res = json.loads(body)
        memo = zip321.memo_text(zip321.parse(res["uri"])[0].memo)
        self.assertTrue(memo.endswith(f"refund:{refund}"))
        self.assertIn("<svg", res["qr_svg"])
        self.assertEqual(self.req("GET", f"{pay_url}/uri?refund=tmEZhbWHTpdKMw5it8YDspUXSMGQyFwovpU")[0], 400)

    def test_unknown_invoice(self):
        self.assertEqual(self.req("GET", "/pay/inv_AAAAAAAAAAAAAAAA")[0], 404)


class ReadOnlyRPCTest(unittest.TestCase):
    def test_spending_methods_are_blocked(self):
        rpc = ZcashRPC("http://127.0.0.1:9", "u", "p", read_only=True)
        for method in ("z_sendmany", "z_exportkey", "dumpprivkey", "z_exportwallet", "walletpassphrase",
                       "z_shieldcoinbase", "sendrawtransaction"):
            with self.assertRaises(ForbiddenMethod):
                rpc.call(method)


if __name__ == "__main__":
    unittest.main()
