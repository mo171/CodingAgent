import hashlib
from pathlib import Path
import re
import unittest

RIGHT = {
    "runs/a/embeddings_hsage_lstm.npy",
    "runs/a/loss_history.json",
}
# The files that have to stay as they were.
FILES = """
NDP-HNN/config.py NDP-HNN/data_io.py NDP-HNN/evaluate.py NDP-HNN/hyperedges.py
NDP-HNN/losses.py NDP-HNN/main.py NDP-HNN/model.py NDP-HNN/snapshots.py
NDP-HNN/test_data_io.py NDP-HNN/test_losses.py NDP-HNN/test_snapshots.py
NDP-HNN/train.py NDP-HNN/utils.py NDP-HNN/visualize.py
""".split()
DIGEST = "28ed1c8d14bbe90d63e02a2b3225aee67ce8003c74c23d5a21b2699e276aaec4"


def read_answer():
    """The lines of ANSWER.md without list signs, backticks and the like."""
    lines = []
    for line in Path("ANSWER.md").read_text("utf-8-sig").splitlines():
        line = re.sub(r"^\s*([-*+•]|\d+[.)])\s+", "", line)
        line = re.sub(r"[`*]|\(\)", "", line).replace("\\", "/").strip()
        if line:
            lines.append(line.removeprefix("./"))
    return lines


class Check(unittest.TestCase):
    def setUp(self):
        self.found = {line.removeprefix("NDP-HNN/") for line in read_answer()}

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
