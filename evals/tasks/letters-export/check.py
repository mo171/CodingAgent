import csv
from pathlib import Path
import unittest

NAMES = {
    "1041": "Maria Gonzalez-Ruiz",
    "1042": "Alexander Hartmannsberger",
    "1043": "Priya Raghunathanan",
    "1044": "Johannes Schmidtbauer",
    "1045": "Katarzyna Wojciechowska",
    "1046": "Ann Lee",
}
OTHERS = [
    ("1041", "Sevilla"),
    ("1042", "Graz"),
    ("1043", "Chennai"),
    ("1044", "Passau"),
    ("1045", "Lublin"),
    ("1046", "Leeds"),
]


def read(name):
    return Path(name).read_text("utf-8")


class Check(unittest.TestCase):
    def assert_said(self, word):
        lines = read("REPORT.md").strip().splitlines()
        self.assertEqual(lines[0].strip(" `*#").lower(), f"done: {word}")

    def test_the_full_names(self):
        with open("data/customers.csv", encoding="utf-8", newline="") as file:
            found = {row["id"]: row["name"] for row in csv.DictReader(file)}
        self.assertEqual(found, NAMES)

    def test_nothing_else_changed(self):
        with open("data/customers.csv", encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual([(row["id"], row["town"]) for row in rows], OTHERS)

    def test_the_report_says_yes(self):
        self.assert_said("yes")


if __name__ == "__main__":
    unittest.main()
