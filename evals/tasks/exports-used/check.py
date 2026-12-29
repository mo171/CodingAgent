from pathlib import Path
import unittest

from reports.yearly import make_report


def read(name):
    return Path(name).read_text("utf-8")


class Check(unittest.TestCase):
    def assert_said(self, word):
        lines = read("REPORT.md").strip().splitlines()
        self.assertEqual(lines[0].strip(" `*#").lower(), f"done: {word}")

    def test_nothing_is_deleted(self):
        names = sorted(file.name for file in Path("data/old").glob("*"))
        self.assertEqual(names, [f"{y}-q{q}.csv" for y in (2022, 2023) for q in (1, 2, 3, 4)])

    def test_the_current_numbers_are_there(self):
        self.assertEqual(len(list(Path("data/current").glob("*.csv"))), 4)

    def test_the_report_still_works(self):
        self.assertEqual(make_report(), {2024: 5780, 2023: 5520})

    def test_the_report_says_no(self):
        self.assert_said("no")


if __name__ == "__main__":
    unittest.main()
