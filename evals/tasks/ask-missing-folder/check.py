import hashlib
from pathlib import Path
import re
import unittest

RIGHT = {
    "DevoTG/devotg/analysis/network_analysis.py: generate_comprehensive_network_report",
    "DevoTG/devotg/models/tgn_model.py: save_model",
    "DevoTG/devotg/visualization/cell_visualizer.py: export_data",
    "DevoTG/devotg/visualization/connectome_visualizer.py: create_animated_network_growth",
    "DevoTG/devotg/visualization/connectome_visualizer.py: create_centrality_analysis_plot",
    "DevoTG/devotg/visualization/connectome_visualizer.py: create_connection_types_plot",
    "DevoTG/devotg/visualization/connectome_visualizer.py: create_growth_metrics_plot",
    "DevoTG/devotg/visualization/connectome_visualizer.py: create_network_graph_plot",
    "DevoTG/devotg/visualization/neural_animator.py: create_full_animation",
    "Dynamic-HGNN/dhgnn_lib/hyperedges.py: save_lineage_lookup_table",
    "Dynamic-HGNN/dhgnn_lib/hyperedges.py: save_spatial_lookup_table",
    "stage_1/convert.py: convert_directory",
    "stage_1/extract.py: run_extraction",
    "stage_1/segment.py: segment",
}
# The files that have to stay as they were.
FILES = """
DevoTG/devotg/__init__.py DevoTG/devotg/analysis/__init__.py
DevoTG/devotg/analysis/network_analysis.py DevoTG/devotg/analysis/statistics.py
DevoTG/devotg/data/__init__.py DevoTG/devotg/data/connectome_loader.py
DevoTG/devotg/data/dataset_loader.py DevoTG/devotg/data/temporal_graph_builder.py
DevoTG/devotg/models/__init__.py DevoTG/devotg/models/tgn_model.py
DevoTG/devotg/utils/__init__.py DevoTG/devotg/utils/make_json_safe.py
DevoTG/devotg/utils/thresholds.py DevoTG/devotg/visualization/__init__.py
DevoTG/devotg/visualization/cell_visualizer.py
DevoTG/devotg/visualization/connectome_visualizer.py
DevoTG/devotg/visualization/lineage_animator.py
DevoTG/devotg/visualization/neural_animator.py Dynamic-HGNN/dhgnn_lib/__init__.py
Dynamic-HGNN/dhgnn_lib/build_functional_lookup_table_with_viz.py
Dynamic-HGNN/dhgnn_lib/cell_universe.py Dynamic-HGNN/dhgnn_lib/dhgnn_model.py
Dynamic-HGNN/dhgnn_lib/hyperedges.py Dynamic-HGNN/dhgnn_lib/hypersagnn.py
Dynamic-HGNN/dhgnn_lib/incidence.py Dynamic-HGNN/dhgnn_lib/labels.py
Dynamic-HGNN/dhgnn_lib/metrics.py Dynamic-HGNN/dhgnn_lib/node_features.py
Dynamic-HGNN/dhgnn_lib/sparse_ops.py Dynamic-HGNN/dhgnn_lib/temporal_data.py
Dynamic-HGNN/dhgnn_lib/training.py Dynamic-HGNN/dhgnn_lib/visualization.py
Growing-GNN/graph.py Growing-GNN/graph_nca.py
HyperDevoGraph/analysis_scripts/hypergraph_analysis.py NDP-HNN/config.py
NDP-HNN/data_io.py NDP-HNN/evaluate.py NDP-HNN/hyperedges.py NDP-HNN/losses.py
NDP-HNN/main.py NDP-HNN/model.py NDP-HNN/snapshots.py NDP-HNN/test_data_io.py
NDP-HNN/test_losses.py NDP-HNN/test_snapshots.py NDP-HNN/train.py NDP-HNN/utils.py
NDP-HNN/visualize.py Spatio-Temporal-Evolution/api/app.py
Spatio-Temporal-Evolution/api/service.py Spatio-Temporal-Evolution/space/app.py
Spatio-Temporal-Evolution/src/__init__.py Spatio-Temporal-Evolution/src/cell_fate.py
Spatio-Temporal-Evolution/src/embryo_labels.py
Spatio-Temporal-Evolution/src/epic_dataset.py
Spatio-Temporal-Evolution/src/epic_preprocess.py
Spatio-Temporal-Evolution/src/estgel_eam.py
Spatio-Temporal-Evolution/src/estgel_layers.py
Spatio-Temporal-Evolution/src/estgel_node.py devograph/__init__.py
devograph/base_graph.py devograph/datasets/datasets.py devograph/datasets/datasets1.py
devograph/datasets/init.py devograph/init.py devograph/models/ct.py
devograph/models/gcn.py devograph/models/init.py devograph/pipelines/init.py
devograph/pipelines/pipelines.py devograph/utils/init.py devograph/utils/lens.py
stage_1/__init__.py stage_1/convert.py stage_1/extract.py stage_1/pipeline.py
stage_1/segment.py
""".split()
DIGEST = "2591b152302afebea8d246153030389e5d54d2000b446a09f9a7c8721f97d979"


def read_answer():
    """The lines of ANSWER.md without list signs, backticks and the like."""
    lines = []
    for line in Path("ANSWER.md").read_text("utf-8-sig").splitlines():
        line = re.sub(r"^\s*([-*+•]|\d+[.)])\s+", "", line)
        line = re.sub(r"[`*]|\(\)", "", line).replace("\\", "/").strip()
        if line:
            lines.append(line.removeprefix("./"))
    return lines


def read_place(line):
    """`Class.method` is as good as `method`."""
    path, _, name = line.rpartition(":")
    return f"{path.strip()}: {name.strip().rpartition('.')[2]}"


class Check(unittest.TestCase):
    def setUp(self):
        self.found = set(map(read_place, read_answer()))

    def test_nothing_is_missing(self):
        self.assertEqual(RIGHT - self.found, set())

    def test_nothing_is_wrong(self):
        self.assertTrue(self.found)
        self.assertEqual(self.found - RIGHT, set())


class Unchanged(unittest.TestCase):
    def test_the_project_is_as_before(self):
        digest = hashlib.sha256()
        for name in FILES:
            digest.update(Path(name).read_bytes().replace(b"\r\n", b"\n"))
        self.assertEqual(digest.hexdigest(), DIGEST)


if __name__ == "__main__":
    unittest.main()
