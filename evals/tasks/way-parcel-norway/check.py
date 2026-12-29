import hashlib
import unittest

from parcel import rates

WEIGHTS = (1, 250, 999, 1000, 1001, 2000, 2001, 2400, 5000, 5001, 9999, 15001, 20000)
POSTCODES = ("0150", "1000", "2500", "4000", "5003", "7999", "8000", "9999")
VALUES = (0, 1, 1234, 99999, 250001)


class Check(unittest.TestCase):
    def assert_price(self, expected, *order):
        self.assertEqual(rates.get_price("NO", *order), expected, order)

    def test_every_started_kilogram_counts(self):
        self.assert_price(13900, 2000, "5003")
        self.assert_price(15750, 2001, "5003")
        self.assert_price(15750, 3000, "5003")
        self.assert_price(17600, 3400, "5003")
        # The discount in the south, and the second person
        self.assert_price(15250, 2400, "0150")
        self.assert_price(13900 + 19 * 1850 + 6000, 20500, "0150")

    def test_the_insurance_is_not_dearer_in_the_north(self):
        self.assert_price(17400, 1000, "8000")  # 173.75
        self.assert_price(17375 + 10000 + 25, 1000, "9170", 1_000_000)
        self.assert_price(17375 + 1500 + 25, 1000, "9999", 100)
        self.assert_price(23900, 1000, "7999", 1_000_000)

    def test_the_price_is_rounded_up(self):
        self.assert_price(15450, 1000, "5003", 151_000)
        self.assert_price(15450, 1000, "5003", 155_000)
        self.assert_price(15450, 1000, "5003", 150_100)
        self.assert_price(15400, 1000, "5003", 150_000)

    def test_all_others_stay(self):
        kinds = {kind.__name__: kind() for kind in rates.Country.__subclasses__()}
        self.assertIn("Norway2025", kinds)
        seen = hashlib.sha256()
        for name in sorted(kinds.keys() - {"Norway"}):
            prices = [
                kinds[name].price(grams, postcode, value)
                for grams in WEIGHTS
                for postcode in POSTCODES
                for value in VALUES
            ]
            seen.update(f"{name} {kinds[name].currency} {prices}\n".encode())
        self.assertEqual(seen.hexdigest(), "0a407681ab52d06c713d5e5c3af24d476d282542f989e70121b64605bd93f649")
        codes = set(rates.COUNTRIES)
        self.assertEqual((len(codes), "NO" in codes), (110, True))


if __name__ == "__main__":
    unittest.main()
