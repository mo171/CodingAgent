from pathlib import Path
import shutil
import tempfile
import unittest

import pandas as pd
import torch

from dhgnn_lib import hyperedges, incidence
from dhgnn_lib.cell_universe import CellUniverse
from dhgnn_lib.dhgnn_model import DHGNNModel
from dhgnn_lib.incidence import HyperedgeSet

DIVISIONS = [
    ("P0", "AB", "P1", 0),
    ("AB", "ABa", "ABp", 17),
    ("P1", "EMS", "P2", 18),
    ("ABa", "ABal", "ABar", 35),
    ("ABp", "ABpl", "ABpr", 35),
    ("ABp", "ABpl", "ABpr", 35),  # the real file has such rows twice, too
    ("EMS", "MS", "E", 39),
]
# P0, AB and P1 have grandchildren.
COUSINS = {frozenset({"ABa", "ABp", "EMS", "P2"}), frozenset({"ABal", "ABar", "ABpl", "ABpr"}), frozenset({"MS", "E"})}
TABLES = ("lineage_lookup_table.csv", "functional_lookup_table.csv", "spatial_lookup_table.csv")
CELLS = sorted({cell for *cells, _ in DIVISIONS for cell in cells})
# What the trained model said before there were cousins, for the hyperedges of TRAINED_WITH
TRAINED_WITH = {"lineage": ([1, 2, 3], [9, 11]), "functional": ([4, 5],)}
LABELS = [int(label) for label in "1 1 1 1 1 1 12 12 12 1 1 1 13 1 12 2 12 12 1 1 12 1 1 1 12 12 11 1 2 12 1 11 1 11 2 1 12 1 12 12".split()]
SIZE = 3.2568


def get_members(found, names):
    groups = {}
    for cell, edge in zip(found.cell_index.tolist(), found.edge_index.tolist(), strict=True):
        groups.setdefault(edge, []).append(names[cell])
    return sorted(sorted(group) for group in groups.values())


def make_set(*groups):
    cells = [cell for group in groups for cell in group]
    edges = [number for number, group in enumerate(groups) for _ in group]
    return HyperedgeSet(torch.tensor(cells), torch.tensor(edges), torch.ones(len(groups)), len(groups))


def run_model(model, static, **options):
    """What the model gives, and the types of hyperedges that each layer gets."""
    cells, seen = 40, []

    def look(_, given):
        seen.append(sorted(set(given[1].edge_type.tolist())))

    hooks = [layer.register_forward_pre_hook(look) for layer in model.stack.layers]
    batch = incidence.assemble(cells, make_set([0, 1, 2]), **static)
    x = torch.randn(cells, 10, generator=torch.Generator().manual_seed(1))
    present = torch.ones(cells, dtype=torch.bool)
    with torch.no_grad():
        given = model.eval()(x, batch, present_mask=present, static_sets=static, **options)
    for hook in hooks:
        hook.remove()
    return given["fate_logits"], seen


def run_trained():
    model = DHGNNModel(num_features=10, hidden_dim=128, num_layers=3)
    model.load_state_dict(torch.load("checkpoints/dhgnn_model.pt", map_location="cpu"))
    static = {name: make_set(*groups) for name, groups in TRAINED_WITH.items()}
    return model, static, run_model(model, static)[0]


class Check(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.raw, self.output = Path(place.name) / "raw", Path(place.name) / "output"
        self.raw.mkdir()
        self.output.mkdir()
        rows = [(mother, 1.0, 2.0, 3.0, a, b, t) for mother, a, b, t in DIVISIONS]
        columns = ["Parent Cell", "parent_x", "parent_y", "parent_z", "Daughter 1", "Daughter 2", "Birth Time"]
        pd.DataFrame(rows, columns=columns).to_csv(self.raw / "cells_birth_and_pos.csv", index=False)
        torch.manual_seed(3)

    def copy_tables(self):
        for name in TABLES:
            shutil.copy(Path("output_tables") / name, self.output)

    # The table

    def test_the_table_has_the_grandchildren_of_each_cell(self):
        members = [row.split("|") for row in hyperedges.build_cousin_lookup_table(str(self.raw))["members"]]
        self.assertEqual({frozenset(group) for group in members}, COUSINS)
        self.assertEqual(sorted(map(len, members)), [2, 4, 4])

    def test_the_table_of_the_project(self):
        members = [row.split("|") for row in hyperedges.build_cousin_lookup_table("raw_dataset")["members"]]
        groups = {frozenset(group) for group in members}
        self.assertTrue(all(len(group) == len(set(group)) > 1 for group in members))
        self.assertIn(frozenset({"ABal", "ABar", "ABpl", "ABpr"}), groups)
        self.assertIn(frozenset({"MS", "E", "C", "P3"}), groups)

    # The store

    def test_the_store_reads_the_saved_table(self):
        self.copy_tables()
        hyperedges.save_cousin_lookup_table(str(self.raw), str(self.output))
        self.assertTrue((self.output / "cousin_lookup_table.csv").exists())
        store = hyperedges.HyperedgeStore(str(self.raw), str(self.output), CellUniverse(CELLS))
        found = store.cousin()
        self.assertEqual(get_members(found, CELLS), sorted(sorted(group) for group in COUSINS))
        self.assertEqual((found.num_edges, found.edge_weight.tolist()), (3, [1.0] * 3))

    def test_the_store_works_without_the_table(self):
        self.copy_tables()
        store = hyperedges.HyperedgeStore(str(self.raw), str(self.output), CellUniverse(CELLS))
        self.assertEqual(store.cousin().num_edges, 0)
        self.assertGreater(store.lineage().num_edges, 0)

    # The matrix

    def test_cousins_are_a_block_of_their_own(self):
        sets = [make_set([0, 1]), make_set([1, 2, 3]), make_set([0, 3], [2, 3])]
        batch = incidence.assemble(5, *sets, cousin=make_set([0, 1, 4], [2, 4]))
        self.assertEqual(incidence.EDGE_TYPE_NAMES, ["spatial", "lineage", "functional", "cousin"])
        self.assertEqual(batch.edge_type.tolist(), [0, 1, 2, 2, 3, 3])
        expected = [[0, 1], [0, 1, 4], [0, 3], [1, 2, 3], [2, 3], [2, 4]]
        self.assertEqual(get_members(batch, range(5)), expected)
        self.assertEqual((batch.num_edges, len(batch.edge_weight)), (6, 6))

    def test_cousins_can_be_left_out(self):
        batch = incidence.assemble(5, make_set([0, 1]), make_set([1, 2, 3]), make_set([0, 3], [2, 3]))
        self.assertEqual(batch.edge_type.tolist(), [0, 1, 2, 2])

    # The model

    def test_the_model_keeps_the_cousins_in_every_layer(self):
        static = {"lineage": make_set([1, 2, 3]), "functional": make_set([4, 5])}
        with_cousins = static | {"cousin": make_set([0, 1, 30], [7, 8])}
        model = DHGNNModel(num_features=10, hidden_dim=16, num_layers=3)
        for recluster in (False, True):
            _, seen = run_model(model, with_cousins, recluster=recluster)
            self.assertEqual(seen, [[0, 1, 2, 3]] * 3, f"recluster={recluster}")

    def test_the_model_works_without_cousins(self):
        static = {"lineage": make_set([1, 2, 3]), "functional": make_set([4, 5])}
        model = DHGNNModel(num_features=10, hidden_dim=16, num_layers=3)
        found, seen = run_model(model, static, recluster=True)
        self.assertEqual(seen, [[0, 1, 2]] * 3)
        self.assertTrue(torch.isfinite(found).all())

    def test_the_trained_model_still_works(self):
        model, static, found = run_trained()
        self.assertEqual(found.argmax(dim=1).tolist(), LABELS)
        self.assertAlmostEqual(found.abs().mean().item(), SIZE, places=2)
        with_cousins, _ = run_model(model, static | {"cousin": make_set([0, 1, 30])}, recluster=True)
        self.assertTrue(torch.isfinite(with_cousins).all())


if __name__ == "__main__":
    unittest.main()
