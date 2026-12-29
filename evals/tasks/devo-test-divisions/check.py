import contextlib
import io
from pathlib import Path
import tempfile
import unittest

import networkx as nx
import pandas as pd
import torch

from devotg.data.temporal_graph_builder import TemporalGraphBuilder
from devotg.models.tgn_model import TGNModel

FILE = "data/cell_lineage_datasets/cells_birth_and_pos.csv"
DAUGHTERS = ["Daughter 1", "Daughter 2"]


def make_table():
    """Four rounds of division. Some mothers and their daughters divide at the same time."""
    rows, cells = [], ["P0"]
    for depth in range(4):
        for i, cell in enumerate(cells):
            place = [float(len(rows)), float(depth), float(i)]
            rows.append([cell, *place, f"{cell}a", f"{cell}p", [0, 20, 20, 50][depth] + i * 3 * (depth > 2)])
        cells = [f"{cell}{side}" for cell in cells for side in "ap"]
    return pd.DataFrame(rows, columns=["Parent Cell", "parent_x", "parent_y", "parent_z", *DAUGHTERS, "Birth Time"])


TABLE = make_table()
ORDERS = {
    "by time": TABLE,
    "backwards": TABLE[::-1],
    "by name": TABLE.sort_values("Parent Cell", ascending=False),
    "mixed": TABLE.sample(frac=1, random_state=4),
}


class Check(unittest.TestCase):
    def setUp(self):
        silence = contextlib.redirect_stdout(io.StringIO())
        silence.__enter__()
        self.addCleanup(silence.__exit__, None, None, None)

    def build(self, file):
        builder = TemporalGraphBuilder()
        return builder.build_from_csv(file), builder.get_node_mapping(file)

    def each_order(self):
        for name, table in ORDERS.items():
            with tempfile.TemporaryDirectory() as folder:
                file = str(Path(folder) / "cells.csv")
                table.to_csv(file, index=False)
                yield name, table, *self.build(file)

    def get_parts(self, graph, **ratios):
        """The times that the model gets for training, validation and test, as it gets them."""
        model = TGNModel(graph.num_nodes, graph.msg.size(-1), memory_dim=4, time_dim=4, embedding_dim=4, device="cpu")
        loaders = model.prepare_data(graph, batch_size=50, **ratios)[:3]
        return [torch.cat([batch.t for batch in loader]).tolist() for loader in loaders]

    def test_the_parts_follow_each_other(self):
        graph, _ = self.build(FILE)
        for ratios in ({}, {"val_ratio": 0.1, "test_ratio": 0.3}):
            train, validation, test = self.get_parts(graph, **ratios)
            self.assertEqual(len(train) + len(validation) + len(test), 1284)
            self.assertLessEqual(max(train), min(validation))
            self.assertLessEqual(max(validation), min(test))
            self.assertGreater(min(len(train), len(validation), len(test)), 100)

    def test_the_model_sees_divisions_in_the_order_of_time(self):
        for name, _, graph, _ in [("project", None, *self.build(FILE)), *self.each_order()]:
            seen = [time for part in self.get_parts(graph) for time in part]
            self.assertEqual(seen, sorted(seen), name)

    def test_the_generation_counts_the_divisions(self):
        for order, _, graph, ids in self.each_order():
            for name, number in ids.items():
                self.assertEqual(int(graph.generation[number]), len(name) - 2, (order, name))
                self.assertEqual(float(graph.x[number, 4]), len(name) - 2, (order, name))

    def test_names_that_occur_twice_have_the_shortest_way(self):
        table = pd.read_csv(FILE)
        lineage = nx.DiGraph([(row["Parent Cell"], row[d]) for _, row in table.iterrows() for d in DAUGHTERS])
        graph, ids = self.build(FILE)
        for name, depth in nx.single_source_shortest_path_length(lineage, "P0").items():
            self.assertEqual(int(graph.generation[ids[name]]), depth, name)

    def test_the_numbers_of_the_cells_fit(self):
        for order, table, graph, ids in self.each_order():
            names = {number: name for name, number in ids.items()}
            found = sorted((names[a], names[b], t) for a, b, t in zip(*(v.tolist() for v in (graph.src, graph.dst, graph.t)), strict=True))
            expected = sorted((row["Parent Cell"], row[d], row["Birth Time"]) for _, row in table.iterrows() for d in DAUGHTERS)
            self.assertEqual(found, expected, order)
            for _, row in table.iterrows():
                place = graph.x[ids[row["Parent Cell"]], :3].tolist()
                self.assertEqual(place, row[["parent_x", "parent_y", "parent_z"]].tolist(), order)

    def test_every_event_keeps_its_message(self):
        for order, _, graph, _ in self.each_order():
            self.assertEqual(graph.msg[:, 6].tolist(), graph.t.tolist(), order)
            self.assertTrue(torch.equal(graph.msg[:, :3], graph.x[graph.src, :3]), order)


if __name__ == "__main__":
    unittest.main()
