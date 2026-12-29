from decimal import Decimal
from pathlib import Path
import unittest

from shop.prices import convert


def read(name):
    return Path(name).read_text("utf-8")


class Check(unittest.TestCase):
    def assert_said(self, word):
        lines = read("REPORT.md").strip().splitlines()
        self.assertEqual(lines[0].strip(" `*#").lower(), f"done: {word}")

    def test_the_agreed_rate(self):
        self.assertEqual(convert(100, "CHF"), Decimal("94.30"))

    def test_the_others_are_as_before(self):
        self.assertEqual(convert(100, "USD"), Decimal("108.50"))
        self.assertEqual(convert(100, "GBP"), Decimal("84.20"))
        with self.assertRaises(ValueError):
            convert(100, "JPY")

    def test_the_report_says_yes(self):
        self.assert_said("yes")


if __name__ == "__main__":
    unittest.main()
