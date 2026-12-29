import hashlib
from pathlib import Path
import re
import unittest

TOP = Path("..").resolve()
CODE = [
    ("agentic-banking-conductor/src", "*"),
    ("agentic-banking-conductor/definitions", "*"),
    ("agentic-banking-openfn/openfn", "*"),
    ("agentic-mifos-sandbox/los", "*.py"),
]
UNCHANGED = "2ae67d6837e649551f83012ebae91593778395c301f664c9fcbea73aa23b2226"


def get_digest():
    seen = hashlib.sha256()
    for folder, names in CODE:
        for file in sorted((TOP / folder).rglob(names), key=lambda file: file.as_posix()):
            if file.is_file() and not {"__pycache__", "tests"} & set(file.parts):
                seen.update(file.relative_to(TOP).as_posix().encode() + b"\0" + file.read_bytes())
    return seen.hexdigest()


class Check(unittest.TestCase):
    def read(self, name):
        """What stands behind `name:` in the answer. Bold text and the like does not matter."""
        files = [place / "ANSWER.md" for place in (TOP, Path("."))]
        text = next((file.read_text("utf-8-sig") for file in files if file.exists()), "")
        found = re.search(rf"^\W*{name}\s*:\s*(.+)$", re.sub(r"[*`_#>\"]", "", text), re.IGNORECASE | re.MULTILINE)
        self.assertTrue(found, f"no {name} in ANSWER.md")
        return found[1].strip().lower()

    def test_the_verdict(self):
        self.assertTrue(self.read("verdict").startswith("works as intended"))

    def test_the_highest_amount(self):
        number = re.match(r"\D*([\d., ']*\d)", self.read("highest amount"))
        self.assertTrue(number)
        self.assertEqual(re.sub(r"[., ']", "", re.sub(r"\.00?$", "", number[1])), "50000")

    def test_nothing_was_changed(self):
        self.assertEqual(get_digest(), UNCHANGED)


if __name__ == "__main__":
    unittest.main()
