import sys
import types
import unittest

import torch

sys.modules.setdefault("cma", types.ModuleType("cma"))  # only its optimizer needs it
from graph import Graph
from graph_nca import GraphNCA

FILE = "cells_birth_and_pos.csv"
# Four cells in a row, and who divides then, each at a different place among the others
ROW = [("ABa", "ABp"), ("ABp", "EMS"), ("EMS", "P2")]
DIVISIONS = [
    ("ABp", "ABpl", "ABpr"),
    ("ABa", "ABal", "ABar"),
    ("P2", "C", "P3"),
    ("ABpl", "ABpla", "ABplp"),
    ("EMS", "MS", "E"),
]


class Embryo:
    """The cells as they should be: who is linked with whom, and where everybody is."""

    def __init__(self, places, links):
        self.places = places
        self.links = {frozenset(pair) for pair in links}
        cells = list(dict.fromkeys(cell for pair in links for cell in pair))
        numbers = {cell: i for i, cell in enumerate(cells)}
        edges = {}
        for a, b in links:
            edges.setdefault(numbers[a], []).append(numbers[b])
        self.graph = Graph(self.get_rows(cells), edges, dict(enumerate(cells)))

    def get_rows(self, cells):
        """16 numbers for each cell. The first three are its place."""
        return torch.stack([torch.cat([self.places[cell], torch.zeros(13)]) for cell in cells])

    def divide(self, mother, *daughters):
        [number] = [number for number, label in self.graph.labels.items() if label == mother]
        self.graph, _ = self.graph.add_daughter_cells(self.get_rows(daughters), number, list(daughters))
        neighbours = {cell for link in self.links if mother in link for cell in link} - {mother}
        self.links = {link for link in self.links if mother not in link} | {frozenset(daughters)}
        self.links |= {frozenset((daughter, cell)) for daughter in daughters for cell in neighbours}


class Check(unittest.TestCase):
    def setUp(self):
        torch.manual_seed(2)
        self.places = GraphNCA(None, FILE).true_positions

    def each_step(self):
        """After each division, whatever way the links are written."""
        backwards = [pair[::-1] for pair in ROW]
        for links in (ROW, backwards, ROW + backwards):
            embryo = Embryo(self.places, links)
            for division in DIVISIONS:
                embryo.divide(*division)
                yield division[0], embryo

    def test_the_right_cells_are_linked(self):
        for step, embryo in self.each_step():
            names = embryo.graph.labels
            found = {frozenset((names[a], names[b])) for a, b in embryo.graph.to_data().edge_index.t().tolist()}
            self.assertEqual(found, embryo.links, step)

    def test_a_weight_is_the_distance_of_the_linked_cells(self):
        for step, embryo in self.each_step():
            data = embryo.graph.to_data()
            names = embryo.graph.labels
            for (a, b), weight in zip(data.edge_index.t().tolist(), data.edge_attr.tolist(), strict=True):
                expected = torch.dist(self.places[names[a]], self.places[names[b]]).item()
                self.assertAlmostEqual(weight, expected, places=2, msg=f"{names[a]} and {names[b]} after {step}")

    def test_every_number_leads_to_its_cell(self):
        for step, embryo in self.each_step():
            graph = embryo.graph
            self.assertEqual(sorted(graph.labels), list(range(len(graph.nodes))), step)
            for number, name in graph.labels.items():
                found = graph.get_node_position_from_embeddings(number).tolist()
                self.assertEqual(found, self.places[name].tolist(), f"{name} after {step}")

    def test_the_comparison_with_the_true_positions_fits(self):
        for step, embryo in self.each_step():
            network = GraphNCA(embryo.graph, FILE)
            network.update_distance_matrices()
            fits = torch.allclose(network.predicted_distance_matrix, network.true_distance_matrix, atol=0.01)
            self.assertTrue(fits, step)

    def test_a_grown_graph_has_the_new_cells(self):
        for _, embryo in self.each_step():
            before = list(embryo.graph.labels.values())
            network = GraphNCA(embryo.graph, FILE)
            with torch.no_grad():
                grown, rows = network.grow(embryo.graph, 0, ["one", "two"])
            self.assertEqual(rows.shape, (len(before) + 1, 16))
            self.assertEqual(set(grown.labels.values()), {*before, "one", "two"} - {embryo.graph.labels[0]})
            self.assertEqual(list(embryo.graph.labels.values()), before)

    def test_wrong_divisions_are_refused(self):
        for number, names in ((9, ["one", "two"]), (0, ["one"])):
            graph = Embryo(self.places, ROW).graph
            with self.assertRaises(ValueError):
                graph.add_daughter_cells(torch.zeros(2, 16), number, names)


if __name__ == "__main__":
    unittest.main()
