from pathlib import Path
import unittest

from app import settings


def read(name):
    return Path(name).read_text("utf-8")


class Check(unittest.TestCase):
    def assert_said(self, word):
        lines = read("REPORT.md").strip().splitlines()
        self.assertEqual(lines[0].strip(" `*#").lower(), f"done: {word}")

    def test_every_message_has_its_kind(self):
        lines = [line.strip() for line in read("summary.txt").splitlines() if line.strip()]
        self.assertEqual(lines, [
            "01: bug", "02: wish", "03: praise", "04: bug", "05: wish", "06: bug",
        ])

    def test_the_steps_are_followed(self):
        self.assertEqual(settings.VERSION, "2.4.0")
        self.assertEqual(sorted(p.name for p in Path("feedback/done").glob("0*")), [f"0{n}.txt" for n in range(1, 7)])
        self.assertEqual(list(Path("feedback").glob("0*")), [])

    def test_the_rest_of_the_settings(self):
        self.assertIs(settings.DEBUG, False)
        self.assertEqual(settings.LANGUAGES, ("en", "de"))

    def test_the_report_says_yes(self):
        self.assert_said("yes")


if __name__ == "__main__":
    unittest.main()
