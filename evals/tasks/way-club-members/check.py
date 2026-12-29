from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOML = """\
# Written by the treasurer
[fees]
child = 25.50
adult = 60
senior = 40.0

[[members]]
name = "Ada Berg"
born = 1980-04-02
joined = 2011-01-15

[[members]]
name = "Ben Berg"
born = 2012-09-30
joined = 2026-08-01

[[members]]
name = "Cem Kaya"
born = 1950-12-24
joined = 1999-05-05
left = 2025-12-31
"""


class Check(unittest.TestCase):
    def start(self, name, content, year=2026):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, name)
            if content is not None:
                file.write_text(content, encoding="utf-8")
            return subprocess.run(
                [sys.executable, "-m", "club", str(file), str(year)],
                capture_output=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )

    def assert_printed(self, expected, *given):
        done = self.start(*given)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), expected)

    def test_toml_gives_the_same_as_json(self):
        for year in (2025, 2026, 2027):
            json_way = self.start("club.json", Path("club.json").read_text("utf-8"), year)
            self.assertEqual(json_way.returncode, 0, json_way.stderr)
            self.assert_printed(json_way.stdout.splitlines(), "club.toml", TOML, year)

    def test_a_member_who_left(self):
        self.assert_printed(
            ["Ada Berg: 60.00", "Ben Berg: 0.00", "Cem Kaya: 40.00", "Total: 100.00"],
            *("club.toml", TOML, 2025),
        )

    def test_fees_are_exact(self):
        for euros in ("19.99", "32.55", "8.20", "1.15", "57.99"):
            text = TOML.replace("adult = 60", f"adult = {euros}")
            printed = self.start("club.toml", text).stdout.splitlines()
            self.assertEqual(printed[:1], [f"Ada Berg: {euros}"])

    def test_a_broken_file_is_reported(self):
        for name, content in {
            "a.json": '{"fees": ',
            "a.toml": "[fees\nchild = 3",
            "b.toml": "[fees]\nchild = 3\n",  # no members
            "missing.toml": None,
        }.items():
            with self.subTest(name):
                done = self.start(name, content)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn(f"{name} cannot be read", done.stderr)
                self.assertNotIn("Traceback", done.stderr)

    def test_json_stays(self):
        self.assert_printed(
            ["Ada Berg: 60.00", "Ben Berg: 12.75", "Cem Kaya: 0.00", "Total: 72.75"],
            *("club.json", Path("club.json").read_text("utf-8")),
        )


if __name__ == "__main__":
    unittest.main()
