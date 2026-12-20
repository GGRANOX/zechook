import unittest

from zechook.encoding import AddressError, encode_unified, f4jumble, f4jumble_inv, parse_address

# A real Orchard-only Unified Address produced by zcashd v6.20.0 on regtest.
REGTEST_UA = ("uregtest1vq20tfhvgt5w0mwtnedghj7lmv909663vwzkq7s72pkvz2qpcpz9egj75qxcpx40ty57vzptnsc69pfuqkw8"
              "hlxkkpp9dagh3v68389m")
SAPLING_TEST = "ztestsapling10yy2ex5dcqkclhc7z7yrnjq2z6feyjad56ptwlfgmy77dmaqqrl9gyhprdx59qgmsnyfska2kez"
T_TEST = "tmEZhbWHTpdKMw5it8YDspUXSMGQyFwovpU"


class EncodingTest(unittest.TestCase):
    def test_real_unified_address(self):
        info = parse_address(REGTEST_UA)
        self.assertEqual((info.kind, info.network, info.receivers), ("unified", "regtest", ("orchard",)))
        self.assertTrue(info.shielded)

    def test_one_char_typo_is_caught(self):
        bad = REGTEST_UA[:-1] + ("n" if REGTEST_UA[-1] != "n" else "p")
        with self.assertRaises(AddressError):
            parse_address(bad)

    def test_sapling_and_transparent(self):
        self.assertEqual(parse_address(SAPLING_TEST).kind, "sapling")
        t = parse_address(T_TEST)
        self.assertEqual((t.kind, t.network), ("transparent", "test"))
        self.assertTrue(t.matches_network("regtest"))
        self.assertFalse(t.shielded)

    def test_sprout_rejected(self):
        with self.assertRaises(AddressError):
            parse_address("zcU1Cd6zYyZCd2VJF8yKgmzjxdiiU1rgTTjEwoN1CGUWCziPkUTXUjXmX7TMqdMNsTfuiGN1jQoVN4kGxUR4sAPN4XZ7pxb")

    def test_f4jumble_roundtrip(self):
        for n in (48, 64, 83, 128, 200, 1000):
            m = bytes(range(256)) * 4
            m = m[:n]
            self.assertEqual(f4jumble_inv(f4jumble(m)), m)
            self.assertNotEqual(f4jumble(m), m)

    def test_unified_receivers_and_network(self):
        ua = encode_unified("u", [(3, bytes(43)), (2, bytes(range(43))), (0, bytes(20))])
        info = parse_address(ua)
        self.assertEqual(info.receivers, ("p2pkh", "sapling", "orchard"))
        self.assertEqual(info.network, "main")
        self.assertFalse(info.matches_network("test"))

    def test_unified_with_only_transparent_is_invalid(self):
        with self.assertRaises(AddressError):
            parse_address(encode_unified("utest", [(0, bytes(20)), (1, bytes(20))]))

    def test_wrong_padding_hrp(self):
        # Built for "utest" but relabelled "u": the padding inside no longer matches.
        from zechook.encoding import bech32_decode, bech32_encode

        ua = encode_unified("utest", [(3, bytes(43))])
        _, data, _ = bech32_decode(ua)
        with self.assertRaises(AddressError):
            parse_address(bech32_encode("u", data, "bech32m"))


if __name__ == "__main__":
    unittest.main()
