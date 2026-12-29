import hashlib
from pathlib import Path
import re
import unittest

RIGHT = {
    "rust/src/domains/bulk.rs: bulk_create_savings_accounts",
    "rust/src/domains/bulk.rs: bulk_deposit_savings",
    "rust/src/domains/clients.rs: close_client",
    "rust/src/domains/clients.rs: create_client",
    "rust/src/domains/loans.rs: apply_late_fee",
    "rust/src/domains/loans.rs: create_group_loan",
    "rust/src/domains/loans.rs: create_loan",
    "rust/src/domains/loans.rs: make_loan_repayment",
    "rust/src/domains/savings.rs: apply_savings_charge",
    "rust/src/domains/savings.rs: create_savings_account",
    "rust/src/domains/savings.rs: deposit_savings",
    "rust/src/domains/savings.rs: withdraw_savings",
}
# The files that have to stay as they were.
FILES = """
rust/src/adapter.rs rust/src/domains/accounting.rs rust/src/domains/bulk.rs
rust/src/domains/charges.rs rust/src/domains/clients.rs rust/src/domains/collaterals.rs
rust/src/domains/groups.rs rust/src/domains/loans.rs rust/src/domains/mod.rs
rust/src/domains/savings.rs rust/src/domains/staff.rs rust/src/embeddings.rs
rust/src/lib.rs rust/src/main.rs rust/src/registry.rs rust/src/server.rs
""".split()
DIGEST = "0c65841d7c18b8d44874c0555f68757a7da1ce803f9f75a112048ad3c4e54c32"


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
