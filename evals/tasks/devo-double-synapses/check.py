import re
import unittest

import matplotlib

matplotlib.use("Agg")
from matplotlib.patches import FancyArrowPatch
import matplotlib.pyplot as plt
import networkx as nx
import pandas as pd

from devotg.analysis.network_analysis import ConnectomeNetworkAnalyzer
from devotg.visualization.connectome_visualizer import ConnectomeVisualizer, InteractiveConnectomeVisualizer

NAMES = ["AVAL", "AVBL", "PVCL", "RIML"]
# (timepoint, source, target, type, weight). PVCL and AVBL have both kinds, at both times.
ROWS = [
    (1, "PVCL", "AVBL", "chemical", 5),
    (1, "PVCL", "AVBL", "electrical", 3),
    (1, "AVBL", "PVCL", "electrical", 3),
    (1, "AVAL", "RIML", "chemical", 2),
    (1, "RIML", "PVCL", "chemical", 4),
    (2, "PVCL", "AVBL", "electrical", 1),
    (2, "PVCL", "AVBL", "chemical", 7),
    (2, "AVBL", "RIML", "chemical", 2),
    (2, "RIML", "AVBL", "chemical", 1),
    (2, "RIML", "AVBL", "electrical", 1),
    (2, "AVAL", "RIML", "chemical", 4),
]
# What goes into and out of each neuron
IN = {1: {"AVBL": 8, "PVCL": 7, "RIML": 2, "AVAL": 0}, 2: {"AVBL": 10, "RIML": 6, "PVCL": 0, "AVAL": 0}}
OUT = {1: {"PVCL": 8, "AVBL": 3, "AVAL": 2, "RIML": 4}, 2: {"PVCL": 8, "AVBL": 2, "RIML": 2, "AVAL": 4}}


def make_tables(rows):
    edges = pd.DataFrame(rows, columns=["timepoint", "source_name", "target_name", "type", "weight"])
    edges["source_id"] = edges["source_name"].map(NAMES.index)
    edges["target_id"] = edges["target_name"].map(NAMES.index)
    edges["time_hours"], edges["stage"] = edges["timepoint"] * 5, "L1"
    nodes = pd.DataFrame({"node_id": range(4), "node_name": NAMES, "node_type": "inter"})
    summary = edges.groupby("timepoint", as_index=False).agg(num_edges=("weight", "size"), total_synapses=("weight", "sum"))
    summary = summary.assign(time_hours=[5, 10], stage="L1", description="L1", num_chemical=1, num_electrical=1)
    return edges, nodes, summary


class Check(unittest.TestCase):
    def setUp(self):
        self.addCleanup(plt.close, "all")

    def each_order(self):
        """The order of the rows has to make no difference."""
        return [make_tables(rows) for rows in (ROWS, ROWS[::-1])]

    # The numbers

    def test_the_importance_counts_all_synapses(self):
        for edges, nodes, _ in self.each_order():
            table = ConnectomeNetworkAnalyzer(edges, nodes).analyze_node_importance_over_time()
            self.assertEqual(len(table), 8)
            for row in table.itertuples():
                expected = (IN[row.timepoint][row.node], OUT[row.timepoint][row.node])
                self.assertEqual((row.weighted_in_degree, row.weighted_out_degree), expected, row)
                self.assertEqual(row.total_weighted_degree, sum(expected))

    def test_the_metrics_of_a_timepoint_count_all_synapses(self):
        for edges, nodes, _ in self.each_order():
            metrics = ConnectomeNetworkAnalyzer(edges, nodes).calculate_network_metrics(1)
            self.assertEqual(dict(metrics["weighted_out_degree"]), OUT[1])
            self.assertEqual(dict(metrics["weighted_in_degree"]), IN[1])

    # What is drawn and shown

    def test_the_heatmap_counts_all_synapses(self):
        for tables in self.each_order():
            figure = InteractiveConnectomeVisualizer(*tables).create_node_importance_heatmap()
            titles = [note.text for note in figure.layout.annotations]
            shown = figure.data[titles.index("Weighted Degree")]
            found = {(int(t), name): shown.z[i][j] for i, name in enumerate(shown.y) for j, t in enumerate(shown.x)}
            self.assertEqual(found, {(t, name): IN[t][name] + OUT[t][name] for t in (1, 2) for name in NAMES})

    def test_the_explorer_shows_all_synapses(self):
        for tables in self.each_order():
            figure = InteractiveConnectomeVisualizer(*tables).create_interactive_network_explorer()
            [texts] = [trace.text for trace in figure.data if trace.name == "Connections"]
            found = {}
            for text in texts:
                source, target, weight = re.search(r"Source: (\w+)<br>Target: (\w+)<br>Weight: ([\d.]+)", text).groups()
                found[source, target] = float(weight)
            expected = {("PVCL", "AVBL"): 8, ("AVBL", "RIML"): 2, ("RIML", "AVBL"): 2, ("AVAL", "RIML"): 4}
            self.assertEqual(found, expected)

    def test_the_lines_are_as_wide_as_all_synapses(self):
        for tables in self.each_order():
            figure = ConnectomeVisualizer(*tables).create_network_graph_plot(timepoint=2)
            [axes] = figure.axes
            widths = sorted(patch.get_linewidth() for patch in axes.patches if isinstance(patch, FancyArrowPatch))
            # The strongest one has 8 synapses, the others have 2, 2 and 4.
            for found, weight in zip(widths, (2, 2, 4, 8), strict=True):
                self.assertAlmostEqual(found, 0.1 + weight / 8 * 10)

    # What worked before

    def test_a_pair_is_still_one_connection(self):
        for edges, nodes, summary in self.each_order():
            analyzer = ConnectomeNetworkAnalyzer(edges, nodes)
            metrics = analyzer.calculate_network_metrics(1)
            self.assertEqual((metrics["num_nodes"], metrics["num_edges"]), (4, 4))
            self.assertAlmostEqual(metrics["density"], 4 / 12)
            pairs = nx.DiGraph([("PVCL", "AVBL"), ("AVBL", "PVCL"), ("AVAL", "RIML"), ("RIML", "PVCL")])
            for name, function in (("betweenness_centrality", nx.betweenness_centrality), ("degree_centrality", nx.degree_centrality)):
                for node, value in function(pairs).items():
                    self.assertAlmostEqual(metrics[name][node], value)
            self.assertAlmostEqual(analyzer.calculate_network_efficiency(1)["diameter"], 3)
            dashboard = InteractiveConnectomeVisualizer(edges, nodes, summary).create_network_analysis_dashboard()
            [shown] = [trace for trace in dashboard.data if trace.name == "Edges"]
            self.assertEqual(list(shown.y), [4, 4])

    def test_the_growth_still_counts_every_synapse_type(self):
        for edges, nodes, _ in self.each_order():
            before = edges.copy()
            analyzer = ConnectomeNetworkAnalyzer(edges, nodes)
            growth = analyzer.analyze_network_growth().set_index("timepoint")
            analyzer.analyze_node_importance_over_time()
            columns = ["num_edges", "num_chemical", "num_electrical", "total_synapses"]
            self.assertEqual(growth.loc[1, columns].tolist(), [5, 3, 2, 17])
            pd.testing.assert_frame_equal(edges, before)


if __name__ == "__main__":
    unittest.main()
