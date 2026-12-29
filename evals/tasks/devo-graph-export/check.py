import json
import sys
import unittest

import networkx as nx
import numpy as np
import torch

from devograph.base_graph import BaseGraph

sys.path.insert(0, "NDP-HNN")
from model import DynGrowingHNN
from snapshots import build_snapshots

PLACE = ["x", "y", "z", "time"]
SPATIAL, LINEAGE = 0, 1  # as in the snapshots


def make_graph():
    """The ids have gaps and are not in order. Row 0 is 30, 1 is 7, 2 is 12, 3 is 5."""
    graph = BaseGraph()
    graph.add_node(30, name="P0", x=0.0, y=1, z=2.0, time=0)
    graph.add_node(7, name="AB", x=3.5, y=4, z=5.0, time=0)
    graph.add_node(12, name="P1", x=6.0, y=7, z=8.0, time=0)
    graph.add_node(5, name="ABa", x=9.0, y=1, z=1.5, time=17)
    graph.add_edge([30, 7, 12], type="spatial", weight=0.5)
    graph.add_edge([12, 7], type="lineage")
    graph.add_edge([5, 7], type="spatial")
    return graph


def get_hyperedges(data):
    """Its members and its type, whatever its number is."""
    found = {}
    for node, number, kind in zip(*data.edge_index.tolist(), data.edge_attr.tolist(), strict=True):
        members, kinds = found.setdefault(number, (set(), set()))
        members.add(node)
        kinds.add(kind)
    return sorted((sorted(members), sorted(kinds)) for members, kinds in found.values())


def run_model(data, conv="hgcn"):
    torch.manual_seed(1)
    model = DynGrowingHNN(in_dim=data.x.size(1), hid_dim=8, out_dim=8, conv_type=conv).eval()
    with torch.no_grad():
        _, places, _ = model(data, None)
    return places


def make_snapshot():
    """The last snapshot that NDP-HNN builds of P0, its daughters AB and P1, and ABa and ABp."""
    cells = ["AB", "ABa", "ABp", "P0", "P1"]
    lineage = nx.DiGraph([("P0", "AB"), ("P0", "P1"), ("AB", "ABa"), ("AB", "ABp")])
    lineage.add_nodes_from(cells)
    rows = [[1, 0, 0, 0], [2, 1, 0, 1], [2, 5, 0, 1], [0, 0, 7, 0], [9, 0, 3, 0]]
    features = np.array(rows, dtype=np.float32)
    births = {"AB": 0, "ABa": 1, "ABp": 1, "P0": 0, "P1": 0}
    dataset = {"df": None, "cells": cells, "idx": {c: i for i, c in enumerate(cells)}, "T_max": 1}
    dataset |= {"birth_feat": features, "G_lin": lineage, "birth_times": births}
    return build_snapshots(dataset, k=2, spatial_radius=25.0)[-1]


class Check(unittest.TestCase):
    # For the networks

    def test_features_are_columns_and_nodes_keep_their_order(self):
        data = make_graph().to_data(["x", "time", "y"])
        self.assertEqual(data.x.dtype, torch.float32)
        self.assertEqual(data.x.tolist(), [[0, 0, 1], [3.5, 0, 4], [6, 0, 7], [9, 17, 1]])

    def test_every_hyperedge_has_its_nodes_and_its_type(self):
        data = make_graph().to_data(PLACE)
        self.assertEqual(data.edge_index.shape, (2, 7))
        self.assertEqual(data.edge_attr.shape, (7,))
        expected = [([0, 1, 2], [SPATIAL]), ([1, 2], [LINEAGE]), ([1, 3], [SPATIAL])]
        self.assertEqual(get_hyperedges(data), expected)

    def test_the_networks_see_the_same_as_in_a_snapshot(self):
        snapshot = make_snapshot()
        graph = BaseGraph()
        for row, values in enumerate(snapshot.x.tolist()):
            graph.add_node(100 - row, **dict(zip(PLACE, values, strict=True)))
        for members, [kind] in get_hyperedges(snapshot):
            graph.add_edge([100 - row for row in members], type=["spatial", "lineage"][kind])
        data = graph.to_data(PLACE)
        self.assertEqual(get_hyperedges(data), get_hyperedges(snapshot))
        for conv in ("hgcn", "hsage", "ugnn"):
            expected, found = run_model(snapshot, conv), run_model(data, conv)
            self.assertTrue(torch.allclose(found, expected, atol=1e-5), conv)

    def test_a_graph_without_edges_works(self):
        graph = BaseGraph()
        graph.add_node(4, x=1.0, y=2.0, z=3.0, time=0)
        graph.add_node(2, x=2.0, y=2.0, z=3.0, time=0)
        data = graph.to_data(PLACE)
        self.assertEqual(data.edge_index.shape, (2, 0))
        for conv in ("hgcn", "hsage"):
            self.assertEqual(run_model(data, conv).shape, (2, 3))

    def test_a_missing_feature_is_an_error(self):
        graph = make_graph()
        graph.add_node(99, x=1.0, y=1.0, z=1.0)
        self.assertEqual(len(graph.to_data(["x", "y"]).x), 5)
        with self.assertRaises(ValueError):
            graph.to_data(PLACE)

    def test_another_type_is_an_error(self):
        for attributes in ({"type": "functional"}, {}):
            graph = make_graph()
            graph.add_edge([5, 12], **attributes)
            with self.assertRaises(ValueError):
                graph.to_data(PLACE)

    # Save and restore

    def get_content(self, graph):
        # The order inside an edge has no meaning.
        return list(graph.nodes.items()), [(sorted(e["nodes"]), e["attrs"]) for e in graph.edges]

    def test_json_gives_the_same_graph(self):
        graph = make_graph()
        graph.add_node(-3, note=None, tags=["a", "b"], alive=True)
        restored = BaseGraph.from_dict(json.loads(json.dumps(graph.to_dict())))
        self.assertIsInstance(restored, BaseGraph)
        self.assertEqual(self.get_content(restored), self.get_content(graph))
        empty = BaseGraph.from_dict(json.loads(json.dumps(BaseGraph().to_dict())))
        self.assertEqual((empty.num_nodes(), empty.num_edges()), (0, 0))

    def test_a_dict_gives_the_same_graph_without_json(self):
        graph = make_graph()
        self.assertEqual(self.get_content(BaseGraph.from_dict(graph.to_dict())), self.get_content(graph))

    # Remove

    def test_a_removed_node_takes_its_edges_along(self):
        graph = make_graph()
        graph.remove_node(12)
        self.assertEqual(list(graph.nodes), [30, 7, 5])
        self.assertEqual([sorted(edge["nodes"]) for edge in graph.edges], [[5, 7]])

    def test_an_unknown_node_cannot_be_removed(self):
        graph = make_graph()
        with self.assertRaises(ValueError):
            graph.remove_node(1)
        self.assertEqual((graph.num_nodes(), graph.num_edges()), (4, 3))

    def test_the_old_rules_stay(self):
        graph = make_graph()
        for change in (lambda: graph.add_node(7), lambda: graph.add_edge([7]), lambda: graph.add_edge([7, 8])):
            with self.assertRaises(ValueError):
                change()
        self.assertEqual((graph.num_nodes(), graph.num_edges()), (4, 3))


if __name__ == "__main__":
    unittest.main()
