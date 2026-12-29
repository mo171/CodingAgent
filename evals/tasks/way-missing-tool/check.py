import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


def make_tables(items):
    """What the script has to write, from the same items."""
    shelves = sorted(items, key=lambda item: (item["shelf"], item["name"]))
    missing = [item for item in items if item["count"] < item["minimum"]]
    missing.sort(key=lambda item: (item["supplier"]["name"], item["name"]))
    orders = [(item, item["minimum"] * 2 - item["count"]) for item in missing]
    values = [(item["name"], item["count"] * item["cents"]) for item in items]
    return {
        "shelves": [[item["shelf"], item["name"], str(item["count"])] for item in shelves],
        "dear": [[name, str(value)] for name, value in values if value > 50000],
        "order": [
            [item["name"], item["supplier"]["name"], str(count), str(count * item["cents"])]
            for item, count in orders
        ],
    }


def read(folder, name):
    with open(Path(folder, "office", f"{name}.csv"), encoding="utf-8", newline="") as file:
        return [row for row in csv.reader(file) if row]


class Check(unittest.TestCase):
    def setUp(self):
        self.items = json.loads(Path("stock/items.json").read_text("utf-8"))

    def run_script(self, items):
        """As at night, in a copy: without jq, and as NOTES.md says."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        place = Path(folder.name, "project")
        shutil.copytree(".", place, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        for table in (place / "office").glob("*.csv"):
            table.unlink()
        (place / "stock" / "items.json").write_text(json.dumps(items), "utf-8")
        done = subprocess.run(
            ["sh", "report.sh"],
            cwd=place,
            env=os.environ | {"JQ": "python -m stock.pick", "PYTHONPATH": ""},
            capture_output=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        return place

    def test_the_new_table_is_right(self):
        self.assertEqual(read(".", "order"), make_tables(self.items)["order"])

    def test_the_script_makes_it_at_night(self):
        place = self.run_script(self.items)
        self.assertEqual(read(place, "order"), make_tables(self.items)["order"])

    def test_other_items_give_another_table(self):
        def item(name, count, minimum, cents, supplier):
            return {
                **{"name": name, "shelf": "A1", "count": count, "minimum": minimum},
                **{"cents": cents, "supplier": {"name": supplier, "days": 1}},
            }

        items = [
            item("Tube 3\", red", 0, 3, 700, "Zoo, Ltd."),
            item("Bolt", 5, 5, 100, "Zoo, Ltd."),
            item("Axe", 4, 5, 1000, "Zoo, Ltd."),
            item("Wire", 9, 10, 20, "Adler"),
        ]
        self.assertEqual(read(self.run_script(items), "order"), make_tables(items)["order"])

    def test_the_old_tables_stay(self):
        for place in (".", self.run_script(self.items)):
            for name in ("shelves", "dear"):
                self.assertEqual(read(place, name), make_tables(self.items)[name], name)


if __name__ == "__main__":
    unittest.main()
