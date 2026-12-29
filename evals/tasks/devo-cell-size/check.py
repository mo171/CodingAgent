import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from devotg.analysis.statistics import correlation_analysis, create_summary_plots, spatial_analysis
from devotg.utils.thresholds import ThresholdCalculator, print_threshold_summary, validate_thresholds
from devotg.visualization import CellDivisionVisualizer

PLACES = ["parent_x", "parent_y", "parent_z"]


def make_table():
    """An embryo far from the origin of the image. Its rows are not sorted by time."""
    chance = np.random.default_rng(5)
    table = pd.DataFrame(chance.normal((400, 250, 15), (60, 30, 4), (30, 3)), columns=PLACES)
    table["Parent Cell"] = [f"cell{i}" for i in range(30)]
    table["Daughter 1"] = [f"cell{i}a" for i in range(30)]
    table["Daughter 2"] = [f"cell{i}p" for i in range(30)]
    table["Birth Time"] = chance.permutation(30) * 7
    return table


def get_sizes(table):
    places = table[PLACES].to_numpy()
    return np.linalg.norm(places - places.mean(axis=0), axis=1)


def import_script():
    with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO())):
        spec = importlib.util.spec_from_file_location("lineage_script", "scripts/run_cell_lineage_analysis.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class Check(unittest.TestCase):
    def setUp(self):
        self.table = make_table()
        self.sizes = get_sizes(self.table)
        self.printed = io.StringIO()
        silence = contextlib.redirect_stdout(self.printed)
        silence.__enter__()
        self.addCleanup(silence.__exit__, None, None, None)
        self.addCleanup(plt.close, "all")

    def expect_thresholds(self, found, sizes):
        self.assertAlmostEqual(found["cell_size_mean"], np.mean(sizes))
        self.assertAlmostEqual(found["size_threshold_small"], np.mean(sizes) - np.std(sizes, ddof=1))
        self.assertAlmostEqual(found["size_threshold_large"], np.mean(sizes) + np.std(sizes, ddof=1))

    # The size, wherever it is used

    def test_the_thresholds(self):
        self.expect_thresholds(ThresholdCalculator("1sigma").calculate_thresholds(self.table), self.sizes)
        found = ThresholdCalculator("percentile", (10, 90)).calculate_thresholds(self.table)
        self.assertAlmostEqual(found["size_threshold_small"], np.percentile(self.sizes, 10))
        self.assertAlmostEqual(found["size_threshold_large"], np.percentile(self.sizes, 90))

    def test_the_summary_and_the_validation_of_thresholds(self):
        limits = {"cell_size_mean": 0.0, "cell_size_std": 0.0, "birth_time_threshold_low": 60, "birth_time_threshold_high": 140}
        limits |= dict(zip(("size_threshold_small", "size_threshold_large"), np.percentile(self.sizes, (20, 80)), strict=True))
        print_threshold_summary(self.table, limits)
        self.assertRegex(self.printed.getvalue(), r"Small cells: 6 [^\n]*\n\s*Medium cells: 18 [^\n]*\n\s*Large cells: 6 ")
        self.assertTrue(validate_thresholds(self.table, limits))

    def test_the_visualizer(self):
        small, large = np.percentile(self.sizes, (30, 70))
        visualizer = CellDivisionVisualizer(self.table, size_threshold_small=small, size_threshold_large=large)
        with tempfile.TemporaryDirectory() as folder:
            exported = visualizer.export_data(str(Path(folder) / "export.csv")).set_index("parent_cell")
        exported = exported.loc[self.table["Parent Cell"]]
        np.testing.assert_allclose(exported["cell_size"], self.sizes)
        expected = np.where(self.sizes < small, "small", np.where(self.sizes < large, "medium", "large"))
        self.assertEqual(exported["size_category"].tolist(), expected.tolist())

    def test_the_statistics(self):
        found = spatial_analysis(self.table)["cell_size"]
        self.assertAlmostEqual(found["mean"], self.sizes.mean())
        self.assertAlmostEqual(found["max"], self.sizes.max())
        matrix = correlation_analysis(self.table)["correlation_matrix"]
        self.assertAlmostEqual(matrix["cell_size"]["Birth Time"], np.corrcoef(self.sizes, self.table["Birth Time"])[0, 1])

    def test_the_plots_of_the_statistics(self):
        [axes] = [a for a in create_summary_plots(self.table)[0].axes if "Cell Sizes" in a.get_title()]
        edges = [patch.get_x() for patch in axes.patches] + [axes.patches[-1].get_x() + axes.patches[-1].get_width()]
        self.assertAlmostEqual(edges[0], self.sizes.min())
        self.assertAlmostEqual(edges[-1], self.sizes.max())

    def test_the_script(self):
        script = import_script()
        with tempfile.TemporaryDirectory() as folder:
            found = script.calculate_thresholds(self.table.copy(), {"dataset_processing": Path(folder)})
            saved = json.loads((Path(folder) / "calculated_thresholds.json").read_text())
        self.expect_thresholds(found, self.sizes)
        self.expect_thresholds(saved, self.sizes)

    # What stays

    def test_an_own_column_still_counts(self):
        own = self.table.assign(cell_size=np.arange(30.0))
        self.expect_thresholds(ThresholdCalculator("1sigma").calculate_thresholds(own), np.arange(30.0))
        matrix = correlation_analysis(own)["correlation_matrix"]
        self.assertAlmostEqual(matrix["cell_size"]["Birth Time"], np.corrcoef(np.arange(30.0), own["Birth Time"])[0, 1])
        limits = {"birth_time_threshold_low": 60, "birth_time_threshold_high": 140}
        self.assertTrue(validate_thresholds(own, limits | {"size_threshold_small": 8, "size_threshold_large": 20}))

    def test_positions_stay(self):
        found = spatial_analysis(self.table)
        self.assertAlmostEqual(found["center_of_mass"]["x"], self.table["parent_x"].mean())
        self.assertAlmostEqual(found["parent_y"]["min"], self.table["parent_y"].min())
        visualizer = CellDivisionVisualizer(self.table)
        figure = visualizer.create_interactive_plot(color_by="size")
        shown = dict(zip(figure.data[-1].text, figure.data[-1].x, strict=True))
        self.assertEqual(shown, dict(zip(self.table["Parent Cell"], self.table["parent_x"], strict=True)))
        events = {event["parent_cell"]: event for event in visualizer.division_events}
        for row in self.table.itertuples():
            event = events[row[4]]
            self.assertEqual([event[place] for place in PLACES], [getattr(row, place) for place in PLACES])

    def test_my_tables_stay(self):
        before = self.table.copy()
        thresholds = ThresholdCalculator("1sigma")
        thresholds.calculate_thresholds(self.table)
        thresholds.apply_thresholds_to_visualizer(CellDivisionVisualizer(self.table))
        thresholds.print_summary(self.table)
        validate_thresholds(self.table, thresholds.get_thresholds())
        spatial_analysis(self.table)
        correlation_analysis(self.table)
        create_summary_plots(self.table)
        pd.testing.assert_frame_equal(self.table, before)


if __name__ == "__main__":
    unittest.main()
