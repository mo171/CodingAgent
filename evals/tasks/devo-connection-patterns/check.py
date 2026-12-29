import unittest

import pandas as pd

from devotg.analysis.network_analysis import ConnectomeNetworkAnalyzer

# The numbers of the timepoints have gaps: 2 comes right before 5.
TIMES = [1, 2, 5, 9]
COLUMNS = ["timepoint", "source_name", "target_name", "type", "weight"]


def make_rows(source, target, kind, weights):
    """One weight for each timepoint. None: no row."""
    return [(t, source, target, kind, w) for t, w in zip(TIMES, weights, strict=True) if w is not None]


class Check(unittest.TestCase):
    def classify(self, *connections):
        """The patterns by (source, target, type). RIML to AVAL is always there."""
        rows = make_rows("RIML", "AVAL", "chemical", (1, 1, 1, 1))
        for connection in connections:
            rows += make_rows(*connection)
        self.edges = pd.DataFrame(rows, columns=COLUMNS)
        self.edges["time_hours"], self.edges["stage"] = self.edges["timepoint"] * 5, "L1"
        names = sorted({*self.edges["source_name"], *self.edges["target_name"]})
        nodes = pd.DataFrame({"node_id": range(len(names)), "node_name": names, "node_type": "inter"})
        self.analyzer = ConnectomeNetworkAnalyzer(self.edges, nodes)
        table = self.analyzer.classify_connections()
        found = {(r.source_name, r.target_name, r.type): (r.pattern, r.changes) for r in table.itertuples()}
        self.assertEqual(len(found), len(table), "a connection has several rows")
        self.assertEqual(found.pop(("RIML", "AVAL", "chemical")), ("stable", 0))
        return found

    def expect(self, weights, pattern, changes):
        found = self.classify(("AVBL", "PVCL", "chemical", weights))
        self.assertEqual(found, {("AVBL", "PVCL", "chemical"): (pattern, changes)}, weights)

    def test_stable(self):
        self.expect((3, 1, 2, 9), "stable", 0)

    def test_gained(self):
        self.expect((None, 1, 1, 1), "gained", 1)
        self.expect((None, None, None, 1), "gained", 1)

    def test_lost(self):
        self.expect((2, None, None, None), "lost", 1)
        self.expect((2, 2, 1, None), "lost", 1)

    def test_transient(self):
        self.expect((None, 2, None, None), "transient", 2)
        self.expect((None, 2, 4, None), "transient", 2)

    def test_everything_else_is_irregular(self):
        self.expect((2, None, 2, 2), "irregular", 2)
        self.expect((2, None, None, 2), "irregular", 2)
        self.expect((2, None, 2, None), "irregular", 3)
        self.expect((None, 2, None, 2), "irregular", 3)

    def test_a_weight_of_zero_is_not_there(self):
        self.expect((0, 1, 1, 1), "gained", 1)
        self.expect((1, 0, 1, 1), "irregular", 2)
        self.assertEqual(self.classify(("AVBL", "PVCL", "chemical", (0, None, 0, 0))), {})

    def test_electrical_synapses_have_no_direction(self):
        found = self.classify(
            ("PVCL", "AVBL", "electrical", (1, 1, None, None)),
            ("AVBL", "PVCL", "electrical", (None, 0, 1, 1)),
            ("SMDL", "AVBL", "electrical", (None, None, 1, None)),
        )
        expected = {("AVBL", "PVCL", "electrical"): ("stable", 0), ("AVBL", "SMDL", "electrical"): ("transient", 2)}
        self.assertEqual(found, expected)

    def test_chemical_synapses_have_a_direction_and_a_type(self):
        found = self.classify(
            ("PVCL", "AVBL", "chemical", (1, 1, None, None)),
            ("AVBL", "PVCL", "chemical", (None, None, 1, 1)),
            ("AVBL", "PVCL", "electrical", (1, 1, 1, 1)),
        )
        expected = {
            ("PVCL", "AVBL", "chemical"): ("lost", 1),
            ("AVBL", "PVCL", "chemical"): ("gained", 1),
            ("AVBL", "PVCL", "electrical"): ("stable", 0),
        }
        self.assertEqual(found, expected)

    def test_the_rest_stays(self):
        self.classify(("AVBL", "PVCL", "chemical", (1, 1, None, None)), ("AVBL", "SMDL", "electrical", (1, 1, 1, 0)))
        pd.testing.assert_frame_equal(self.analyzer.edges_df, self.edges)
        stable, developmental, variable = self.analyzer.analyze_connection_stability()
        self.assertEqual((len(stable), len(developmental), len(variable)), (0, 2, 1))


if __name__ == "__main__":
    unittest.main()
