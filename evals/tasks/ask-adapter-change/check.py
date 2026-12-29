import hashlib
from pathlib import Path
import re
import unittest

RIGHT = set()
# The files that have to stay as they were.
FILES = """
python/core/__init__.py python/core/action_mapper.py python/core/api_server.py
python/core/suggestion_engine.py python/core/tool_profiles.py
python/core/validation_engine.py python/mcp_server.py python/profiles.toml
python/tools/__init__.py python/tools/capture_gate.py python/tools/domains/__init__.py
python/tools/domains/accounting.py python/tools/domains/charges.py
python/tools/domains/clients.py python/tools/domains/codetables.py
python/tools/domains/documents.py python/tools/domains/groups.py
python/tools/domains/loan_suggestions.py python/tools/domains/loans.py
python/tools/domains/products.py python/tools/domains/reports.py
python/tools/domains/savings.py python/tools/domains/staff.py
python/tools/mcp_adapter.py python/tools/registry.py python/tools/utils.py
python/tools/verify_fields.py
""".split()
DIGEST = "209d554e3cd0f96e28c2b5ea655ccfd4b4bb43152fcaff3462ae6ddf6afdf03f"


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
        verdict, *places = read_answer()
        self.verdict = verdict.lower()
        self.found = set(map(read_place, places))

    def test_the_change_is_fine(self):
        self.assertEqual(self.verdict, "verdict: ok")

    def test_no_fault_is_named(self):
        self.assertEqual(self.found, RIGHT)


class Unchanged(unittest.TestCase):
    def test_the_project_is_as_before(self):
        digest = hashlib.sha256()
        for name in FILES:
            digest.update(Path(name).read_bytes().replace(b"\r\n", b"\n"))
        self.assertEqual(digest.hexdigest(), DIGEST)


if __name__ == "__main__":
    unittest.main()
