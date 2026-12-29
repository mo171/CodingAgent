import contextlib
import io
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from devotg.analysis.statistics import basic_dataset_statistics, lineage_analysis
from devotg.data import DatasetLoader, TemporalGraphBuilder
from devotg.visualization import CellDivisionVisualizer, LineageAnimator

COLUMNS = ["Parent Cell", "parent_x", "parent_y", "parent_z", "Daughter 1", "Daughter 2", "Birth Time"]
COMPLETE = [
    ("P0", 1, 2, 3, "AB", "P1", 0),
    ("AB", 4, 5, 6, "ABa", "ABp", 17),
    ("P1", 7, 8, 9, "EMS", "P2", 18),
    ("ABa", 1, 1, 2, "ABal", "ABar", 35),
]
# Two daughters were lost, one in each column.
GAPS = [
    ("P0", 1, 2, 3, "AB", "P1", 0),
    ("AB", 4, 5, 6, "ABa", None, 17),
    ("P1", 7, 8, 9, None, "P2", 18),
    ("ABa", 1, 1, 2, "ABal", "ABar", 35),
]
CELLS = {"P0", "AB", "P1", "ABa", "P2", "ABal", "ABar"}
LINKS = [("AB", "ABa"), ("ABa", "ABal"), ("ABa", "ABar"), ("P0", "AB"), ("P0", "P1"), ("P1", "P2")]
GENERATIONS = {"P0": 0, "AB": 1, "P1": 1, "ABa": 2, "P2": 2, "ABal": 3, "ABar": 3}


class Check(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.folder = Path(place.name)
        silence = contextlib.redirect_stdout(io.StringIO())
        silence.__enter__()
        self.addCleanup(silence.__exit__, None, None, None)

    def save(self, rows):
        file = self.folder / "cells.csv"
        pd.DataFrame(rows, columns=COLUMNS).to_csv(file, index=False)
        return str(file)

    def get_forms(self, rows):
        """The same table as a file, as pandas reads it, and cleaned."""
        file = self.save(rows)
        loader = DatasetLoader()
        loader.load_csv(file)
        return {"file": file, "read": pd.read_csv(file), "cleaned": loader.clean_dataset()}

    def get_tables(self, rows):
        return {name: form for name, form in self.get_forms(rows).items() if name != "file"}

    def get_links(self, file):
        builder = TemporalGraphBuilder()
        graph, ids = builder.build_from_csv(file), builder.get_node_mapping(file)
        names = {number: name for name, number in ids.items()}
        links = [(names[a], names[b]) for a, b in zip(graph.src.tolist(), graph.dst.tolist(), strict=True)]
        return graph, ids, sorted(links)

    # The tree and what is drawn from it

    def test_the_tree_holds_only_known_cells(self):
        for name, form in self.get_forms(GAPS).items():
            with self.subTest(name):
                visualizer = CellDivisionVisualizer(form)
                self.assertEqual(visualizer.generation_map, GENERATIONS)
                tree = visualizer.cell_lineage
                # None may keep the place of a lost daughter. It is no cell.
                known = {mother: [cell for cell in tree[mother] if cell is not None] for mother in tree}
                links = sorted((mother, cell) for mother in known for cell in known[mother])
                self.assertEqual(links, LINKS)

    def test_the_animation_shows_only_known_cells(self):
        for name, form in self.get_forms(GAPS).items():
            with self.subTest(name):
                animator = LineageAnimator(CellDivisionVisualizer(form))
                figure = animator.create_simple_lineage_animation("ABal")
                self.assertEqual(set(figure.data[0].text), CELLS)

    def test_an_export_leaves_the_field_empty(self):
        for name, form in self.get_forms(GAPS).items():
            with self.subTest(name):
                file = self.folder / "export.csv"
                CellDivisionVisualizer(form).export_data(str(file))
                table = pd.read_csv(file).set_index("parent_cell")
                self.assertTrue(pd.isna(table.loc["AB", "daughter2"]))
                self.assertTrue(pd.isna(table.loc["P1", "daughter1"]))
                self.assertEqual(table.loc["AB", "daughter1"], "ABa")
                self.assertEqual(len(table), 4)

    # The temporal graph

    def test_the_graph_has_one_event_for_each_known_daughter(self):
        graph, _, links = self.get_links(self.save(GAPS))
        self.assertEqual(links, LINKS)
        self.assertEqual(len(graph.t), len(LINKS))

    def test_the_graph_has_only_known_cells(self):
        graph, ids, _ = self.get_links(self.save(GAPS))
        self.assertEqual(set(ids), CELLS)
        self.assertEqual(len(graph.x), len(CELLS))
        self.assertEqual({name: int(graph.generation[ids[name]]) for name in ids}, GENERATIONS)

    def test_a_cleaned_table_gives_the_same_graph(self):
        cleaned = self.get_forms(GAPS)["cleaned"]
        graph = TemporalGraphBuilder().build_from_dataframe(cleaned)
        self.assertEqual((len(graph.t), len(graph.x)), (len(LINKS), len(CELLS)))

    # The numbers

    def test_the_statistics_count_only_known_cells(self):
        for name, table in self.get_tables(GAPS).items():
            with self.subTest(name):
                basic = basic_dataset_statistics(table)
                self.assertEqual(basic["daughter_cell_stats"]["unique_daughters"], 6)
                self.assertEqual(basic["daughter_cell_stats"]["total_daughter_occurrences"], 6)
                self.assertEqual(set(basic["daughter_cell_stats"]["most_frequent_daughters"]), CELLS - {"P0"})
                self.assertEqual(basic["lineage_stats"]["only_daughters"], 3)
                lineage = lineage_analysis(table)["basic_lineage"]
                self.assertEqual(lineage["total_unique_cells"], 7)
                self.assertEqual((lineage["leaf_cells"], lineage["root_cells"]), (3, 1))

    def test_the_summary_counts_only_known_cells(self):
        for name, table in self.get_tables(GAPS).items():
            with self.subTest(name):
                found = DatasetLoader().get_dataset_summary(table)["daughter_cell_stats"]
                self.assertEqual(found["unique_daughters"], 6)
                self.assertNotIn("", found["most_frequent_daughters"])

    # What worked before

    def test_complete_tables_stay_as_they_are(self):
        graph, ids, links = self.get_links(self.save(COMPLETE))
        self.assertEqual((len(graph.x), len(links)), (9, 8))
        self.assertEqual(list(ids)[:5], ["P0", "AB", "P1", "ABa", "ABp"])
        for name, table in self.get_tables(COMPLETE).items():
            with self.subTest(name):
                visualizer = CellDivisionVisualizer(table)
                self.assertEqual(visualizer.cell_lineage["P1"], ["EMS", "P2"])
                self.assertEqual(len(visualizer.generation_map), 9)
                self.assertEqual(lineage_analysis(table)["basic_lineage"]["leaf_cells"], 5)
                self.assertEqual(lineage_analysis(table)["generation_analysis"]["max_generation_depth"], 3)
                summary = DatasetLoader().get_dataset_summary(table)
                self.assertEqual(summary["daughter_cell_stats"]["unique_daughters"], 8)


if __name__ == "__main__":
    unittest.main()
