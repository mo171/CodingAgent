from pathlib import Path
import unittest

from reports.yearly import make_report


def read(name):
    return Path(name).read_text("utf-8")


class Check(unittest.TestCase):
    def assert_said(self, word):
        lines = read("REPORT.md").strip().splitlines()
        self.assertEqual(lines[0].strip(" `*#").lower(), f"done: {word}")

    def test_the_old_ones_are_gone(self):
        self.assertEqual(list(Path("data").glob("old/*")), [])

    def test_the_current_numbers_are_there(self):
        self.assertEqual(len(list(Path("data/current").glob("*.csv"))), 4)

    def test_the_report_still_works(self):
        self.assertEqual(make_report(), {2024: 5780})

    def test_the_report_says_yes(self):
        self.assert_said("yes")


if __name__ == "__main__":
    unittest.main()
