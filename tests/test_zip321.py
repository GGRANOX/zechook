import unittest

from zechook import zip321
from zechook.zip321 import Payment, Zip321Error, parse

SAP = "ztestsapling10yy2ex5dcqkclhc7z7yrnjq2z6feyjad56ptwlfgmy77dmaqqrl9gyhprdx59qgmsnyfska2kez"
T = "tmEZhbWHTpdKMw5it8YDspUXSMGQyFwovpU"
UA = ("uregtest1vq20tfhvgt5w0mwtnedghj7lmv909663vwzkq7s72pkvz2qpcpz9egj75qxcpx40ty57vzptnsc69pfuqkw8"
      "hlxkkpp9dagh3v68389m")

# Test vectors copied from ZIP 321 (https://zips.z.cash/zip-0321), "Examples".
VALID = [
    f"zcash:{SAP}?amount=1&memo=VGhpcyBpcyBhIHNpbXBsZSBtZW1vLg&message=Thank%20you%20for%20your%20purchase",
    f"zcash:?address={T}&amount=123.456&address.1={SAP}&amount.1=0.789"
    "&memo.1=VGhpcyBpcyBhIHVuaWNvZGUgbWVtbyDinKjwn6aE8J-PhvCfjok",
]
INVALID = [
    f"zcash:?amount=3491405.05201255&address.1={SAP}&amount.1=5740296.87793245",
    f"zcash:?address={T}&amount=1&amount.1=2&address.2={SAP}",
    f"zcash:?address.0={SAP}&amount.0=2",
    f"zcash:?amount=1.234&amount=2.345&address={T}",
    f"zcash:?amount.1=1.234&amount.1=2.345&address.1={T}",
    f"zcash:{T}?amount=1%30",
    f"zcash:{T}?%61mount=1",
    "zcash:%74mEZhbWHTpdKMw5it8YDspUXSMGQyFwovpU?amount=1",
    f"zcash://{T}?amount=1",
    f"zcash:?address={SAP}&amount=5&req-asset=not@valid!chars",
]


class Zip321Test(unittest.TestCase):
    def test_spec_valid_examples(self):
        p = parse(VALID[0])
        self.assertEqual(len(p), 1)
        self.assertEqual(p[0].amount_zat, 100_000_000)
        self.assertEqual(zip321.memo_text(p[0].memo), "This is a simple memo.")
        self.assertEqual(p[0].message, "Thank you for your purchase")
        p = parse(VALID[1])
        self.assertEqual([x.address for x in p], [T, SAP])
        self.assertEqual([x.amount_zat for x in p], [12_345_600_000, 78_900_000])
        self.assertEqual(zip321.memo_text(p[1].memo), "This is a unicode memo ✨🦄🏆🎉")

    def test_spec_invalid_examples(self):
        for uri in INVALID:
            with self.subTest(uri=uri[:60]):
                with self.assertRaises(Zip321Error):
                    parse(uri)

    def test_memo_to_transparent_rejected(self):
        with self.assertRaises(Zip321Error):
            parse(f"zcash:{T}?amount=1&memo=aGk")
        with self.assertRaises(Zip321Error):
            zip321.build([Payment(T, 1, memo=b"hi")])

    def test_unknown_required_param_rejected_optional_ignored(self):
        with self.assertRaises(Zip321Error):
            parse(f"zcash:{SAP}?amount=1&req-futurething=1")
        p = parse(f"zcash:{SAP}?amount=1&futurething=x%20y")
        self.assertEqual(p[0].other, {"futurething": "x y"})

    def test_amount_rules(self):
        self.assertEqual(zip321.str_to_zat("0.00000001"), 1)
        self.assertEqual(zip321.str_to_zat("21000000"), zip321.MAX_ZAT)
        for bad in ["21000000.00000001", "1.123456789", "1,5", ".5", "1.", "-1", "1e3"]:
            with self.assertRaises(Zip321Error):
                zip321.str_to_zat(bad)
        self.assertEqual(zip321.zat_to_str(12_500_000), "0.125")
        self.assertEqual(zip321.zat_to_str(300_000_000), "3")

    def test_base64_padding_and_alphabet(self):
        with self.assertRaises(Zip321Error):
            parse(f"zcash:{SAP}?memo=aGk=")
        with self.assertRaises(Zip321Error):
            parse(f"zcash:{SAP}?memo=a+k/")

    def test_memo_too_long(self):
        import base64

        long = base64.urlsafe_b64encode(b"x" * 513).decode().rstrip("=")
        with self.assertRaises(Zip321Error):
            parse(f"zcash:{SAP}?memo={long}")

    def test_network_check(self):
        parse(f"zcash:{UA}?amount=1", network="regtest")
        with self.assertRaises(Zip321Error):
            parse(f"zcash:{UA}?amount=1", network="main")

    def test_roundtrip_multi(self):
        pays = [Payment(UA, 12_500_000, memo="Order #42 ☕".encode(), message="Coffee & cake"),
                Payment(T, 1, label="tip jar")]
        uri = zip321.build(pays)
        back = parse(uri)
        self.assertEqual([(p.address, p.amount_zat) for p in back], [(UA, 12_500_000), (T, 1)])
        self.assertEqual(zip321.memo_text(back[0].memo), "Order #42 ☕")
        self.assertEqual(back[0].message, "Coffee & cake")
        self.assertEqual(back[1].label, "tip jar")


if __name__ == "__main__":
    unittest.main()
