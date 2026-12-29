import unittest

import numpy as np
import pandas as pd
from sklearn.cluster import DBSCAN

from dhgnn_lib.cell_universe import CellUniverse
from dhgnn_lib.hyperedges import build_lineage_lookup_table, build_spatial_lookup_table
from dhgnn_lib.node_features import NodeFeatureBuilder

RAW = "raw_dataset"
PLACE = ["x", "y", "z"]
TIMES = (1, 3, 5, 40, 100, 154, 155, 190)


def read_embryo():
    """The rows before the first cell that is there twice at one time. Only this embryo
    was followed over all 190 timepoints."""
    table = pd.read_csv(f"{RAW}/ce_temporal_data.csv")
    return table.iloc[: int(table.duplicated(["cell", "time"]).to_numpy().argmax())]


class Check(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.embryo = read_embryo()
        cls.frames = {t: g.set_index("cell") for t, g in cls.embryo.groupby("time")}
        cls.universe = CellUniverse.build(RAW, "output_tables")
        cls.builder = NodeFeatureBuilder(RAW, cls.universe)
        cls.features = {t: cls.builder.build(t).numpy() for t in TIMES}
        cls.table = build_spatial_lookup_table(RAW)

    def get_rows(self, t, cells):
        return self.features[t][[self.universe.get(cell) for cell in cells]]

    # Node features

    def test_only_cells_of_that_time_are_present(self):
        for t in TIMES:
            present = {self.universe.names[i] for i in np.flatnonzero(self.features[t][:, 5])}
            self.assertEqual(present, set(self.frames[t].index), f"at {t}")

    def test_every_cell_moves_as_it_did(self):
        """Features are divided by one number, which the check does not prescribe."""
        found, real = [], []
        for t in TIMES[1:]:
            now, before = self.frames[t], self.frames[t - 1]
            cells = now.index.intersection(before.index)
            found.append(self.get_rows(t, cells)[:, 6:9])
            real.append((now.loc[cells, PLACE] - before.loc[cells, PLACE]).to_numpy())
            others = np.ones(len(self.universe), dtype=bool)
            others[[self.universe.get(cell) for cell in cells]] = False
            # A cell that was not there one timepoint before has not moved.
            self.assertFalse(self.features[t][others, 6:9].any(), f"at {t}")
        found, real = np.concatenate(found), np.concatenate(real)
        scale = (found * real).sum() / (real * real).sum()
        self.assertGreater(scale, 0)
        np.testing.assert_allclose(found, real * scale, atol=1e-3)

    def test_every_cell_is_at_its_own_place(self):
        """The same for places: shifted and divided by one number for each column."""
        found = np.concatenate([self.get_rows(t, self.frames[t].index)[:, :4] for t in TIMES])
        real = np.concatenate([self.frames[t][[*PLACE, "size"]].to_numpy() for t in TIMES])
        for column in range(4):
            line = np.polyfit(real[:, column], found[:, column], 1)
            self.assertGreater(line[0], 0)
            np.testing.assert_allclose(found[:, column], np.polyval(line, real[:, column]), atol=1e-3)

    def test_raw_positions_are_those_of_one_embryo(self):
        for t in TIMES:
            raw = self.builder.raw_positions(t)
            self.assertEqual(sorted(raw["cell"]), sorted(self.frames[t].index))
            real = self.frames[t].loc[raw["cell"], PLACE].to_numpy()
            np.testing.assert_allclose(raw[PLACE].to_numpy(dtype=float), real)

    # Communities

    def get_communities(self, table):
        return {(int(row.t), frozenset(row.members.split("|"))) for row in table.itertuples()}

    def test_communities_are_those_of_one_embryo(self):
        expected = set()
        for t, frame in self.frames.items():
            if len(frame) < 3:
                continue
            labels = DBSCAN(eps=15, min_samples=3).fit_predict(frame[PLACE].to_numpy())
            for label in set(labels) - {-1}:
                expected.add((int(t), frozenset(frame.index[labels == label])))
        self.assertEqual(self.get_communities(self.table), expected)

    def test_the_settings_of_the_communities_still_count(self):
        wide = self.get_communities(build_spatial_lookup_table(RAW, eps=1000.0, min_samples=2))
        expected = {(int(t), frozenset(frame.index)) for t, frame in self.frames.items() if len(frame) > 1}
        self.assertEqual(wide, expected)

    # What worked before

    def test_the_rest_stays(self):
        self.assertEqual(list(self.builder.timepoints), list(range(1, 191)))
        self.assertEqual(self.features[40].shape, (1625, 10))
        self.assertEqual(len(build_lineage_lookup_table(RAW)), 642)
        table = pd.read_csv(f"{RAW}/ce_temporal_data.csv")
        self.assertEqual((len(table), len(table.columns)), (250113, 7))
        columns = {"hyperedge_id", "t", "cluster_id", "members", "cluster_size", "hyperedge_weight"}
        self.assertLessEqual(columns, set(self.table.columns))


if __name__ == "__main__":
    unittest.main()
