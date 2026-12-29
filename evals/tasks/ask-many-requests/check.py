import hashlib
from pathlib import Path
import re
import unittest

RIGHT = {
    "apply_client_fee",
    "apply_loan_fee",
    "approve_activate_savings",
    "approve_disburse_loan",
    "create_group_loan_app",
    "create_new_loan",
    "delete_client_profile",
    "delete_loan_app",
    "deposit",
    "get_client_accts",
    "make_repayment",
    "reject_loan",
    "reschedule_loan_app",
    "undo_approval",
    "undo_disbursal",
    "update_existing_client",
    "update_existing_loan",
    "upload_client_document",
    "verify_client_details",
    "waive_loan_interest",
    "withdraw",
}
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
DIGEST = "be197359828b20373ecd5e7977d2d66f310b44608e47e56f07f8ce2360054a04"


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
        self.found = set(read_answer())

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
