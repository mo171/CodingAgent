import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import torch

from data_io import load_dataset
import main
from model import DynGrowingHNN
from snapshots import build_snapshots
from train import train_model

COLUMNS = ["Parent Cell", "parent_x", "parent_y", "parent_z", "Daughter 1", "Daughter 2", "Birth Time"]
DIVISIONS = [
    ("P0", 0.0, 0.0, 0.0, "AB", "P1", 0),
    ("AB", 1.0, 0.5, 0.0, "ABa", "ABp", 2),
    ("P1", 2.0, 0.0, 0.4, "EMS", "P2", 3),
    ("ABa", 3.0, 0.7, 0.1, "ABal", "ABar", 5),
]
STEPS = 6  # one for each time from 0 to 5


class Check(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.folder = Path(place.name)
        pd.DataFrame(DIVISIONS, columns=COLUMNS).to_csv(self.folder / "cells.csv", index=False)
        self.addCleanup(torch.set_num_threads, torch.get_num_threads())
        torch.set_num_threads(1)

    def run_main(self, name, epochs, *options):
        """Returns the embeddings and the history that it has written."""
        output = self.folder / name
        arguments = ["main.py", "--csv", str(self.folder / "cells.csv"), "--save_dir", str(output)]
        arguments += ["--emb", str(output / "found.npy"), "--epochs", str(epochs), "--hid", "8", "--out", "8"]
        with patch.object(sys, "argv", [*arguments, *options]), contextlib.redirect_stdout(io.StringIO()):
            main.main()
        return np.load(output / "found.npy"), json.loads((output / "loss_history.json").read_text())

    def expect_same(self, found, expected, note=""):
        self.assertEqual(found[1].keys(), expected[1].keys(), note)
        for name, values in expected[1].items():
            self.assertEqual(len(found[1][name]), len(values), f"{note} {name}")
            np.testing.assert_allclose(found[1][name], values, rtol=1e-5, err_msg=f"{note} {name}")
        np.testing.assert_allclose(found[0], expected[0], rtol=1e-4, atol=1e-6, err_msg=note)

    def expect_no_difference(self, *options):
        file = str(self.folder / "run.pt")
        whole = self.run_main("whole", 4, *options)
        self.run_main("first", 2, "--checkpoint", file, *options)
        self.expect_same(self.run_main("second", 4, "--resume", file, *options), whole, " ".join(options))

    def test_two_parts_give_the_same_as_one_go(self):
        for conv, rnn in (("hgcn", "gru"), ("hsage", "lstm"), ("ugnn", "rnn")):
            self.expect_no_difference("--conv", conv, "--rnn", rnn)

    def test_also_with_the_transformer(self):
        self.expect_no_difference("--tf")

    def test_many_parts_in_one_file(self):
        file = str(self.folder / "run.pt")
        self.run_main("part", 1, "--checkpoint", file)
        for epochs in (2, 3):
            self.run_main("part", epochs, "--resume", file, "--checkpoint", file)
        self.expect_same(self.run_main("part", 4, "--resume", file), self.run_main("whole", 4))

    def test_a_run_that_breaks_off_keeps_the_last_epoch(self):
        file = str(self.folder / "run.pt")
        step, count = torch.optim.Adam.step, []

        def break_off(*arguments, **more):
            count.append(1)
            if len(count) > 2 * STEPS + 3:
                raise KeyboardInterrupt
            return step(*arguments, **more)

        # Whether main.py ends with an error or in peace is its own business.
        ends = (KeyboardInterrupt, SystemExit, FileNotFoundError)
        with patch.object(torch.optim.Adam, "step", break_off), contextlib.suppress(*ends):
            self.run_main("broken", 4, "--tf", "--checkpoint", file)
        self.assertGreater(len(count), 2 * STEPS + 3)
        found = self.run_main("second", 4, "--tf", "--resume", file)
        self.expect_same(found, self.run_main("whole", 4, "--tf"))

    def test_nothing_is_trained_if_the_number_is_reached(self):
        file = str(self.folder / "run.pt")
        expected = self.run_main("whole", 3, "--checkpoint", file)
        for epochs in (3, 2):
            self.expect_same(self.run_main(f"again{epochs}", epochs, "--resume", file), expected)

    def test_other_settings_are_an_error(self):
        file = str(self.folder / "run.pt")
        self.run_main("first", 1, "--checkpoint", file)
        others = [("--conv", "hsage"), ("--rnn", "rnn"), ("--tf",), ("--hid", "16"), ("--out", "4")]
        others += [("--k", "2"), ("--radius", "9"), ("--lr", "0.01")]
        for number, options in enumerate(others):
            with self.subTest(options), contextlib.redirect_stderr(io.StringIO()):
                stopped = False
                try:
                    self.run_main(f"other{number}", 2, "--resume", file, *options)
                except SystemExit as error:
                    stopped = error.code not in (None, 0)
                except (ValueError, RuntimeError, KeyError, TypeError):
                    stopped = True
                self.assertTrue(stopped, "it goes on with other settings")
                self.assertFalse((self.folder / f"other{number}" / "loss_history.json").exists())

    def test_training_from_python_works_as_before(self):
        dataset = load_dataset(str(self.folder / "cells.csv"))
        snapshots = build_snapshots(dataset, k=5, spatial_radius=25.0)
        torch.manual_seed(42)
        model = DynGrowingHNN(hid_dim=8, out_dim=8)
        with contextlib.redirect_stdout(io.StringIO()):
            trained, history = train_model(model, snapshots, dataset, epochs=2, lr=1e-3, device="cpu")
        self.assertIs(trained, model)
        expected = self.run_main("whole", 2)[1]
        np.testing.assert_allclose(history["loss"], expected["loss"], rtol=1e-5)
        self.assertEqual(len(list((self.folder / "whole").iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
