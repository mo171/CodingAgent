import hashlib
from pathlib import Path
import re
import unittest

TOP = Path("..").resolve()
FILES = """
dhgnn_lib/__init__.py
dhgnn_lib/build_functional_lookup_table_with_viz.py
dhgnn_lib/cell_universe.py
dhgnn_lib/dhgnn_model.py
dhgnn_lib/hyperedges.py
dhgnn_lib/hypersagnn.py
dhgnn_lib/incidence.py
dhgnn_lib/labels.py
dhgnn_lib/metrics.py
dhgnn_lib/node_features.py
dhgnn_lib/sparse_ops.py
dhgnn_lib/temporal_data.py
dhgnn_lib/training.py
dhgnn_lib/visualization.py
output_tables/functional_lookup_table.csv
output_tables/lineage_lookup_table.csv
output_tables/spatial_lookup_table.csv
raw_dataset/Alignment_map_csv.csv
raw_dataset/CE_cell_graph_data_processed.csv
raw_dataset/Connectome.csv
raw_dataset/ce_temporal_data.csv
raw_dataset/cells_birth_and_pos.csv
""".split()
UNCHANGED = "5f3d486ef420be9ef7a8437d884165463e14bc56416bd84fd87dec784f0a6535"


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
        self.assertEqual(self.read_number("cells with generation 0"), "442")

    def test_the_highest_generation(self):
        self.assertEqual(self.read_number("highest generation"), "11")

    def test_nothing_was_changed(self):
        self.assertEqual(get_digest(), UNCHANGED)


if __name__ == "__main__":
    unittest.main()
