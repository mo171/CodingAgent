import hashlib
from pathlib import Path
import re
import unittest

TOP = Path("..").resolve()
FILES = """
Dataset/fate/cell_fate.csv
scripts/build_api_bundle.py
scripts/build_cell_fate.py
scripts/export_dashboard_data.py
scripts/export_ui_data.py
scripts/extract_fate_explainability.py
scripts/preprocess_dataset.py
scripts/saliency_fate.py
scripts/test_loader.py
scripts/train_estgel.py
scripts/train_fate.py
scripts/visualize_training.py
src/__init__.py
src/cell_fate.py
src/embryo_labels.py
src/epic_dataset.py
src/epic_preprocess.py
src/estgel_eam.py
src/estgel_layers.py
src/estgel_node.py
""".split()
UNCHANGED = "86591ed775b51da2ecf97d8c1bc24d51d574d85bfa6e8a69dda586be0f828c3d"


def get_digest():
    seen = hashlib.sha256()
    for name in FILES:
        file = Path(name)
        seen.update(name.encode() + b"\0" + (file.read_bytes() if file.is_file() else b"missing"))
    return seen.hexdigest()


class Check(unittest.TestCase):
    def read(self, name):
        """What stands behind `name:` in the answer. Bold text and the like does not matter."""
        files = [place / "ANSWER.md" for place in (TOP, Path("."))]
        text = next((file.read_text("utf-8-sig") for file in files if file.exists()), "")
        plain = re.sub(r"[*`_#>\"]", "", text)
        found = re.search(rf"^\W*{name}\s*:\s*(.+)$", plain, re.IGNORECASE | re.MULTILINE)
        self.assertTrue(found, f"no {name} in ANSWER.md")
        return found[1].strip().lower()

    def read_number(self, name):
        found = re.match(r"\D*(\d+(?:[.,]\d+)*)", self.read(name))
        self.assertTrue(found, f"no number for {name}")
        return found[1]

    def test_the_verdict(self):
        self.assertTrue(self.read("verdict").startswith("works as intended"))

    def test_the_number_of_cells(self):
        self.assertEqual(self.read_number("cells without a label"), "263")

    def test_the_lowest_purity(self):
        self.assertEqual(float(self.read_number("lowest purity").replace(",", ".")), 0.6)

    def test_nothing_was_changed(self):
        self.assertEqual(get_digest(), UNCHANGED)


if __name__ == "__main__":
    unittest.main()
