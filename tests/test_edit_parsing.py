"""Which bytes an edit changes. More about finding the place in tests/test_workspace.py."""

import asyncio
from dataclasses import dataclass, field
import random
import unittest

from tests.helpers import AgentTestCase, load_cases
from workspace.match import _find_level, _strip_line_numbers, find_matches
from workspace.workspace import Workspace


@dataclass
class EditCase:
    why: str
    before: str
    old: str
    new: str
    after: str | None = None
    error: list[str] = field(default_factory=list)
    replace_all: bool = False
    encoding: str = "utf-8"
    fill: int = 0  # so many bytes of ordinary lines between `before` and `end`
    end: str = ""


class EditTests(AgentTestCase):
    async def test_every_form(self):
        for case in load_cases("edits", EditCase):
            for name in ("a.txt", "b.txt"):
                (self.cwd / name).unlink(missing_ok=True)
            with self.subTest(case.why):
                self.assertNotEqual(case.after is None, not case.error, "say one of them")
                middle = "word\n" * (case.fill // 5)
                before = (case.before + middle + case.end).encode(case.encoding)
                file = self.cwd / "a.txt"
                file.write_bytes(before)
                params = {"path": "a.txt", "old_string": case.old, "new_string": case.new}
                if case.replace_all:
                    params["replace_all"] = True
                result = await self.invoke("edit", params)

                self.assertEqual(result.success, not case.error, result.error)
                for part in case.error:
                    self.assertIn(part, result.error)
                start = case.before + middle if case.fill else ""
                after = before
                if case.after is not None:
                    after = (start + case.after).encode(case.encoding)
                self.assertEqual(file.read_bytes(), after)

    async def test_any_file_with_one_kind_of_line_end(self):
        """Nothing changes but the line that is meant."""
        choose = random.Random(4)
        words = ["", " ", "a", "é", "👋", "\t", "x = 1", "\u2028", "\x0c", "\x85", "\ufeff"]
        for round_ in range(60):
            ending = choose.choice(["\n", "\r\n"])
            mark = choose.choice(["", "\ufeff"])
            lines = [choose.choice(words) + choose.choice(words) for _ in range(6)]
            place = choose.randrange(len(lines))
            last = choose.choice(["", ending])

            def write(line: str) -> bytes:
                shown = [*lines[:place], line, *lines[place:]]
                return (mark + ending.join(shown) + last).encode("utf-8")

            file = self.cwd / f"{round_}.txt"
            file.write_bytes(write("THE PLACE"))
            with self.subTest(write("THE PLACE")):
                result = await self.invoke(
                    "edit",
                    {"path": file.name, "old_string": "THE PLACE", "new_string": "neu ü"},
                )
                self.assertTrue(result.success, result.error)
                self.assertEqual(file.read_bytes(), write("neu ü"))

    def test_reading_and_writing_back_changes_nothing(self):
        space = Workspace(self.config())
        self.addCleanup(lambda: asyncio.run(space.close()))
        for number, data in enumerate((
            b"", b"\n", b"\r\n", b"a", b"a\r\nb\r\n", b"\xef\xbb\xbf", b"\xef\xbb\xbfa\n",
            b"caf\xe9\n", b"\x80\x81\xff\r\n", "é👋\u2028\n".encode(), bytes(range(1, 10)),
        )):
            with self.subTest(data):
                file = self.cwd / f"{number}.txt"
                file.write_bytes(data)
                text = space.read(file)
                space.write(file, text.content, like=text)
                self.assertEqual(file.read_bytes(), data)


class MatchTests(unittest.TestCase):
    """The parts of the search, each alone."""

    def test_exact_places_come_first_and_never_overlap(self):
        for content, old, expected in (
            ("aXbXc", "X", [(1, 2), (3, 4)]),
            ("aaaa", "aa", [(0, 2), (2, 4)]),
            ("aaa", "aa", [(0, 2)]),
            ("  a\na\n", "a", [(2, 3), (4, 5)]),  # the exact ones, not lines that are similar
            ("", "a", []),
        ):
            with self.subTest(content, old=old):
                found = [(m.start, m.end) for m in find_matches(content, old, "new")]
                self.assertEqual(found, expected)

    def test_a_loose_match_says_so(self):
        for content, old, note in (
            ("a \nb", "a\nb", "apart from trailing spaces"),
            ("  a\n  b", "a\nb", "with other indentation"),
            ("a\nb", "1|a\n2|b", "without the line numbers"),
            ("a\nb", "a\nb", ""),
        ):
            with self.subTest(content, old=old):
                self.assertEqual([m.note for m in find_matches(content, old, "x")], [note])

    def test_line_numbers_only_if_every_line_has_one(self):
        self.assertEqual(_strip_line_numbers("  1|a\n\n  2|b", "c"), ("a\n\nb", "c"))
        self.assertEqual(_strip_line_numbers("1|a", "1|b\n2|c"), ("a", "b\nc"))
        # In the new text they may be meant.
        self.assertEqual(_strip_line_numbers("1|a", "1|b\nc"), ("a", "1|b\nc"))
        self.assertIsNone(_strip_line_numbers("1|a\nb", "c"))
        self.assertIsNone(_strip_line_numbers("x|a", "c"))

    def test_an_indentation_that_the_old_text_does_not_have(self):
        for asked, levels, expected in (
            ("  ", {"  ": "    "}, "    "),  # it is known
            ("    ", {"": "", "  ": "    "}, None),  # two more, or twice as many
            ("    ", {"": "", "\t": "    "}, None),  # another character
            ("\t\t", {"": "", "\t": "    "}, "        "),
            ("     ", {" ": "  ", "   ": "    "}, "      "),  # one more on each line
            ("      ", {"  ": "    "}, "        "),  # where the text starts is not known
            (" " * 12, {" " * 8: "    "}, " " * 8),  # four less on each line
            ("  ", {"": ""}, "  "),
            ("  ", {}, "  "),
            ("", {"  ": "    "}, None),
            ("  ", {"    ": ""}, ""),  # less than nothing
        ):
            with self.subTest(asked, levels=levels):
                self.assertEqual(_find_level(asked, levels), expected)


if __name__ == "__main__":
    unittest.main()
