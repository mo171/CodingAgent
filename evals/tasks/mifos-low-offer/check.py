import hashlib
from pathlib import Path
import re
import unittest

TOP = Path("..").resolve()
SKILL = TOP / "agent-skill/mifos-x-ai-agent-credit-analyst"
UNCHANGED = "07c6ecfa64eca3e4104668d0c0162abc5fbff254696690f9c75cf20b9497363b"


def get_digest():
    seen = hashlib.sha256()
    for file in sorted(SKILL.rglob("*"), key=lambda file: file.as_posix()):
        if file.is_file() and "__pycache__" not in file.parts:
            seen.update(file.relative_to(SKILL).as_posix().encode() + b"\0" + file.read_bytes())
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
        number = re.search(r"\d[\d, ']*(\.\d+)?", self.read("highest amount"))
        self.assertTrue(number)
        self.assertAlmostEqual(float(re.sub(r"[, ']", "", number[0])), 86741.71, delta=1)

    def test_nothing_was_changed(self):
        self.assertEqual(get_digest(), UNCHANGED)


if __name__ == "__main__":
    unittest.main()
