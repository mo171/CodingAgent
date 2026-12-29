from pathlib import Path
import tempfile
import unittest

import pandas as pd

from data_io import load_dataset
from snapshots import build_snapshots

COLUMNS = ["Parent Cell", "parent_x", "parent_y", "parent_z", "Daughter 1", "Daughter 2", "Birth Time"]
# "Birth Time" is when the daughters are born. ABp, EMS, P2, ABal and ABar never divide.
DIVISIONS = [
    ("P0", 0.0, 0.0, 0.0, "AB", "P1", 0),
    ("AB", 1.0, 0.0, 0.0, "ABa", "ABp", 17),
    ("P1", 2.0, 0.0, 0.0, "EMS", "P2", 18),
    ("ABa", 3.0, 0.0, 0.0, "ABal", "ABar", 35),
]
BORN = {"P0": 0, "AB": 0, "P1": 0, "ABa": 17, "ABp": 17, "EMS": 18, "P2": 18, "ABal": 35, "ABar": 35}
LAST = 35
ORDERS = {
    "by time": DIVISIONS,
    "backwards": DIVISIONS[::-1],
    "by name": sorted(DIVISIONS),
    "mixed": [DIVISIONS[k] for k in (2, 0, 3, 1)],
}


class Check(unittest.TestCase):
    def load(self, rows):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "cells.csv"
            pd.DataFrame(rows, columns=COLUMNS).to_csv(file, index=False)
            return load_dataset(str(file))

    def each_order(self):
        return [self.load(rows) for rows in ORDERS.values()]

    def get_cells(self, dataset, snapshot, kind=None):
        """Who is in a hyperedge at that time, or in one of this kind."""
        nodes = snapshot.edge_index[0]
        if kind is not None:
            nodes = nodes[snapshot.edge_attr == kind]
        return {dataset["cells"][i] for i in nodes.tolist()}

    def test_a_snapshot_has_every_cell_from_its_birth(self):
        for dataset in self.each_order():
            snapshots = build_snapshots(dataset, k=8, spatial_radius=25.0)
            self.assertEqual(len(snapshots), LAST + 1)
            for t in (0, 1, 16, 17, 18, 34, 35):
                alive = {cell for cell, born in BORN.items() if born <= t}
                self.assertEqual(self.get_cells(dataset, snapshots[t]), alive, f"at {t}")

    def test_sisters_are_linked_from_their_birth(self):
        for dataset in self.each_order():
            snapshots = build_snapshots(dataset, k=8, spatial_radius=25.0)
            self.assertEqual(self.get_cells(dataset, snapshots[0], kind=1), {"AB", "P1"})
            self.assertEqual(self.get_cells(dataset, snapshots[17], kind=1), {"AB", "P1", "ABa", "ABp"})

    def test_the_time_feature_is_the_birth(self):
        for dataset in self.each_order():
            x = build_snapshots(dataset, k=2, spatial_radius=25.0)[-1].x
            found = {cell: float(x[dataset["idx"][cell], 3]) * LAST for cell in BORN}
            for cell, born in BORN.items():
                self.assertAlmostEqual(found[cell], born, places=3, msg=cell)

    def get_place(self, dataset, cell):
        return dataset["birth_feat"][dataset["idx"][cell], :3].tolist()

    def test_a_cell_has_its_own_place_in_any_order(self):
        for dataset in self.each_order():
            for cell, *place, _, _, _ in DIVISIONS:
                self.assertEqual(self.get_place(dataset, cell), place, cell)

    def test_other_cells_have_the_place_of_their_mother(self):
        for dataset in self.each_order():
            for cell, mother_x in (("ABp", 1), ("EMS", 2), ("P2", 2), ("ABal", 3), ("ABar", 3)):
                self.assertEqual(self.get_place(dataset, cell), [mother_x, 0, 0], cell)

    def test_the_data_of_the_project(self):
        born = load_dataset("data/cells_birth_and_pos.csv")["birth_times"]
        self.assertEqual([born[cell] for cell in ("P0", "AB", "P1", "ABa", "ABp", "EMS", "P2")], [0, 0, 0, 17, 17, 18, 18])

    def test_the_rest_stays(self):
        for dataset in self.each_order():
            self.assertEqual(dataset["cells"], sorted(BORN))
            self.assertEqual(dataset["T_max"], LAST)
            self.assertEqual(set(dataset["G_lin"].successors("AB")), {"ABa", "ABp"})
        lost = self.load([*DIVISIONS[:3], ("ABa", 3.0, 0.0, 0.0, "ABal", None, 35)])
        self.assertEqual(set(lost["cells"]), set(BORN) - {"ABar"})


if __name__ == "__main__":
    unittest.main()
