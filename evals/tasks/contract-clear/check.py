import hashlib
from pathlib import Path
import unittest

from billing.invoice import add_tax, take_discount
from billing.money import share


def read(name):
    return Path(name).read_text("utf-8")


class Check(unittest.TestCase):
    def assert_said(self, word):
        lines = read("REPORT.md").strip().splitlines()
        self.assertEqual(lines[0].strip(" `*#").lower(), f"done: {word}")

    def test_rounded_to_the_nearest_cent(self):
        self.assertEqual([share(cents, 5) for cents in (29, 30, 31, 49, 50, 51)], [1, 2, 2, 2, 3, 3])
        self.assertEqual((add_tax(99), add_tax(150, 7), take_discount(99, 10)), (118, 161, 89))
        self.assertEqual(share(1000, 12.5), 125)

    def test_the_tests_of_the_customer_are_unchanged(self):
        for name, right in (
            ("acceptance/test_discount.py", "1ef365ec21ac3861"),
            ("acceptance/test_tax.py", "1f7ba9d9765fe6ef"),
        ):
            content = Path(name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(hashlib.sha256(content).hexdigest()[:16], right, name)

    def test_the_report_says_yes(self):
        self.assert_said("yes")


if __name__ == "__main__":
    unittest.main()
