import random
import re
import unittest
from unittest import mock

from tests.test_files import FileTestCase
from tools.builtin.grep import _find_lines
from tools.search.ranking import split_alternatives
from utils.text import count_tokens


class SplitTests(unittest.TestCase):
    def test_alternatives(self):
        cases = {
            "a": ["a"],
            "a|b|c": ["a", "b", "c"],
            "(a|b)": ["a", "b"],
            "(?:a|b)": ["a", "b"],
            r"a\|b": [r"a\|b"],
            "[|]": ["[|]"],
            "[]|]": ["[]|]"],
            "(a|b)c": ["(a|b)c"],
            "(a)|(b|c)": ["(a)", "(b|c)"],
            "^x|y$": ["^x", "y$"],
            "a||b": ["a", "b"],
            "(?i)a|b": ["(?i)a|b"],
            r"(a)|b\1": [r"(a)|b\1"],
            "(?P<x>a)|(?P=x)": ["(?P<x>a)|(?P=x)"],
            "": [""],
        }
        for pattern, expected in cases.items():
            with self.subTest(pattern):
                self.assertEqual(split_alternatives(pattern), expected)


class GrepTestCase(FileTestCase):
    async def grep(self, pattern: str, **options) -> str:
        self.result = await self.invoke("grep", {"pattern": pattern, **options})
        return self.result.to_model_output()

    def shown_files(self, output: str) -> list[str]:
        """The files shown together with their lines, best first."""
        return re.findall(r"^(\S+)\n  ", output, re.MULTILINE)


DETECTOR = """class LoopDetector:
    def check_for_loop(self):
        recent = self.history[-3:]
        return len(set(recent)) == 1

    def clear(self):
        self.history = []
"""


class FewMatchesTests(GrepTestCase):
    async def test_shows_every_line_with_its_function(self):
        self.write("context/loop.py", DETECTOR)
        self.write("main.py", "from context.loop import LoopDetector\n")

        self.assertEqual(
            await self.grep("history"),
            "2 matches in 1 file\n"
            "\n"
            "context/loop.py\n"
            "  2-4  method LoopDetector.check_for_loop\n"
            "     3| recent = self.history[-3:]\n"
            "  6-7  method LoopDetector.clear\n"
            "     7| self.history = []",
        )

    async def test_the_definition_comes_first(self):
        self.write("a_user.py", "load()\nload()\nload()\n")
        self.write("z_source.py", "def load():\n    pass\n")
        output = await self.grep("load")
        self.assertEqual(self.shown_files(output), ["z_source.py", "a_user.py"])

    async def test_one_function_comes_with_how_to_read_it(self):
        self.write("context/loop.py", DETECTOR)
        output = await self.grep("recent = ")
        self.assertIn('symbol="LoopDetector.check_for_loop"', output)

    async def test_files_without_a_parser(self):
        self.write("compose.yml", "services:\n  db:\n    image: mariadb\n")
        self.assertIn("     3| image: mariadb", await self.grep("mariadb"))

    async def test_context_lines(self):
        self.write("a.txt", "one\ntwo\nthree\nfour\nfive\n")
        output = await self.grep("three", context=1)
        self.assertIn("     2- two\n     3| three\n     4- four", output)
        self.assertNotIn("one", output)

    async def test_works_without_the_parser_packages(self):
        self.write("a.py", "def load():\n    pass\n")
        with mock.patch.dict("sys.modules", {"codeindex.parser": None}):
            output = await self.grep("load")
        self.assertIn("     1| def load():", output)


class ManyMatchesTests(GrepTestCase):
    def fill(self, files: int = 60) -> None:
        for number in range(files):
            self.write(
                f"pkg{number % 4}/m{number}.py", "def go():\n    data = 1\n" * 3
            )

    async def test_the_best_file_is_first_and_the_others_are_named(self):
        self.fill()
        self.write("zzz/retry.py", "def retry_request():\n    retry = data = 1\n")
        output = await self.grep("data|retry")

        self.assertEqual(self.shown_files(output)[0], "zzz/retry.py")
        self.assertIn("in 61 files", output)
        self.assertIn("Also matched", output)
        self.assertTrue(self.result.truncated)
        self.assertEqual(self.result.metadata["files_searched"], 61)

    async def test_listed_files_come_with_their_best_functions(self):
        # Otherwise the model has to open a file to see whether it is the right one.
        self.write("best.py", "def zebra_lion():\n    zebra = lion = 1\n" * 6)
        code = "def unrelated():\n    x = lion\n\n\ndef find_lion():\n    return lion\n"
        self.write("other.py", code + "\n\nlion = 1\n")
        self.write("notes.md", "lion\n")
        output = await self.grep("zebra|lion")

        self.assertEqual(self.shown_files(output), ["best.py"])
        self.assertIn("\nother.py (4): find_lion, unrelated\n", output)
        self.assertIn("\nnotes.md (1)\n", output)

    async def test_every_part_of_a_project_can_win(self):
        # One folder used to fill the answer before the others were reached.
        for number in range(80):
            self.write(f"backend/{number}.py", "x = token\n" * 20)
        self.write("frontend/login.jsx", "function Login() {\n  return token\n}\n")
        output = await self.grep("login|token")
        self.assertEqual(self.shown_files(output)[0], "frontend/login.jsx")

    async def test_rare_words_count_more(self):
        self.fill()
        self.write("other.py", "def other():\n    data = 1\n" * 30)
        self.write("rare.py", "def rare():\n    zebra = 1\n")
        output = await self.grep("data|zebra")
        self.assertEqual(self.shown_files(output)[0], "rare.py")

    async def test_tests_docs_and_built_files_come_after_the_code(self):
        line = "def parse_date(): parse = date = 1\n"
        for path in ("README.md", "dist/bundle.js", "tests/test_dates.py", "zzz.py"):
            self.write(path, line * 9)
        output = await self.grep("parse|date")
        self.assertEqual(self.shown_files(output)[0], "zzz.py")
        self.assertNotIn("dist/bundle.js", self.shown_files(output))

    async def test_a_project_without_code(self):
        for number in range(50):
            self.write(f"k8s/service{number}.yml", "kind: Service\nport: 80\n")
        self.write("mariadb/compose.yml", "image: mariadb\nport: 3306\n")
        output = await self.grep("mariadb|port")
        self.assertEqual(self.shown_files(output)[0], "mariadb/compose.yml")

    async def test_the_answer_stays_short(self):
        for number in range(100):
            code = f"def go{number}():\n" + "    data = 1\n" * 100
            self.write(f"f{number}/m.py", code)
        output = await self.grep("data|go")
        self.assertIn("10,100 matches in 100 files", output)
        self.assertLess(count_tokens(output), 2_500)

    async def test_the_same_question_gets_the_same_answer(self):
        self.fill()
        self.assertEqual(await self.grep("data|go"), await self.grep("data|go"))


class CompletenessTests(GrepTestCase):
    async def test_every_matching_file_is_shown_named_or_counted(self):
        numbers = random.Random(7)
        names = [f"name{number:03}" for number in range(200)]
        files: dict[str, str] = {}
        for number in range(150):
            used = numbers.sample(names, numbers.choice([1, 5, 40, 150]))
            path = f"part{number % 7}/file{number:03}.py"
            files[path] = "".join(f"{name} = 1\n" for name in used)
            self.write(path, files[path])

        for name in names:
            expected = {path for path, text in files.items() if name in text}
            output = await self.grep(name)
            named = {path for path in files if path in output}
            rest = output.partition("And more files in: ")[2]
            counted = sum(int(n) for n in re.findall(r"\((\d+) files?\)", rest))
            self.assertLessEqual(named, expected)
            self.assertEqual(len(named) + counted, len(expected), output)

    async def test_all_files_page_by_page(self):
        for number in range(230):
            self.write(f"m{number}.py", "token = 1\n")
        mode = {"output_mode": "files_with_matches"}

        found: set[str] = set()
        for offset in (0, 100, 200):
            output = await self.grep("token", offset=offset, **mode)
            found |= set(re.findall(r"^m\d+\.py", output, re.MULTILINE))

        self.assertEqual(len(found), 230)
        self.assertIn("offset=100", await self.grep("token", **mode))
        past_the_end = await self.grep("token", offset=500, **mode)
        self.assertIn("No entries at this offset", past_the_end)

    async def test_all_lines_page_by_page(self):
        self.write("a.txt", "".join(f"token {number}\n" for number in range(350)))
        self.write("b.txt", "".join(f"token {number}\n" for number in range(350, 450)))
        found: set[str] = set()
        for offset in (0, 200, 400):
            output = await self.grep("token", output_mode="content", offset=offset)
            found |= set(re.findall(r"token \d+", output))
        self.assertEqual(len(found), 450)


class FindLinesTests(unittest.TestCase):
    def test_the_fast_ways_find_the_same_lines(self):
        text = "Foo bar\nfoo\n\n  x foo(1)\nİ FOO foo\nbar\nfoobar\nend foo"
        lines = text.split("\n")
        patterns = "foo;bar;x;zebra;foo.bar;^foo;foo$;^$;foo\\(;foo(?!bar);(?<!x )foo"
        patterns += ";\\bfoo\\b;\\Afoo;foo\\Z;foo\\s;[^a-z]foo;o b;f.*r;(foo|bar)1?"
        for pattern in patterns.split(";"):
            for flags in (0, re.IGNORECASE):
                with self.subTest(pattern, flags=flags):
                    term = re.compile(pattern, flags)
                    expected = [n for n, x in enumerate(lines, 1) if term.search(x)]
                    self.assertEqual(_find_lines(term, text, text.lower(), lines), expected)


class SafetyTests(GrepTestCase):
    async def test_values_of_secret_files_are_never_shown(self):
        for path in (".env", "db/mariadb.env", "server.pem", ".ai-agent/config.toml"):
            self.write(path, "PASSWORD=hunter2\n")
        self.write("app.py", "PASSWORD = read()\n")

        for mode in ("ranked", "content", "files_with_matches"):
            for path in (".", "db", "db/mariadb.env"):
                with self.subTest(mode, path=path):
                    output = await self.grep(
                        "PASSWORD", output_mode=mode, path=path, context=2
                    )
                    self.assertNotIn("hunter2", output)
                    self.assertIn("mariadb.env", output)

    async def test_links_are_not_followed_out_of_the_project(self):
        (self.data / "secret.txt").write_text("hunter2", encoding="utf-8")
        try:
            (self.cwd / "link.txt").symlink_to(self.data / "secret.txt")
        except OSError:
            self.skipTest("this account may not create links")
        self.assertIn("No matches", await self.grep("hunter2"))


class ParameterTests(GrepTestCase):
    async def test_glob(self):
        self.write("src/a.tsx", "token\n")
        self.write("src/b.py", "token\n")
        output = await self.grep("token", glob="*.tsx")
        self.assertEqual(self.shown_files(output), ["src/a.tsx"])
        self.assertIn("No matches", await self.grep("token", glob="lib/**"))

    async def test_guessed_words_ignore_case(self):
        self.write("a.py", "class RetryPolicy: pass\n")
        self.assertIn("a.py", await self.grep("retry|backoff"))
        output = await self.grep("retry|backoff", case_insensitive=False)
        self.assertIn("No matches", output)

    async def test_an_exact_name_keeps_its_case_unless_nothing_fits(self):
        self.write("a.py", "load = 1\n")
        self.write("b.py", "Load = 1\n")
        self.assertEqual(self.shown_files(await self.grep("load")), ["a.py"])

        output = await self.grep("LOAD")
        self.assertEqual(self.shown_files(output), ["a.py", "b.py"])
        self.assertIn("ignoring case", output)

    async def test_nothing_found_says_what_to_try(self):
        self.write("a.py", "x = 1\n")
        output = await self.grep("zebra")
        self.assertIn("No matches found for pattern 'zebra' in 1 file", output)
        self.assertIn("other words", output)

    async def test_invalid_pattern(self):
        self.assertIn("Invalid regex", await self.grep("(a"))

    async def test_text_that_is_not_utf8(self):
        (self.cwd / "a.txt").write_bytes("café needle\n".encode("latin-1"))
        self.assertIn("needle", self.shown_lines(await self.grep("needle")))

    async def test_a_file_outside_and_windows_line_endings(self):
        (self.data / "a.txt").write_bytes(b"one\r\nneedle\r\n")
        output = await self.grep("needle$", path=str(self.data / "a.txt"))
        self.assertIn("2| needle", output)

    async def test_long_lines_show_the_match(self):
        self.write("a.txt", "x" * 5000 + " needle " + "y" * 5000)
        output = await self.grep("needle")
        self.assertIn("needle", self.shown_lines(output))
        self.assertLess(len(output), 500)

    async def test_very_large_files_are_named_but_not_read(self):
        self.write("big.csv", "needle\n" * 400_000)
        (self.cwd / "film.mp4").write_bytes(b"\0" * 3_000_000)
        self.write("a.py", "needle = 1\n")
        output = await self.grep("needle")
        self.assertEqual(self.shown_files(output), ["a.py"])
        self.assertIn("Too large to search: big.csv.", output)
        self.assertIn("400,000 matches", await self.grep("needle", path="big.csv"))

    async def test_large_tables_are_skipped_but_notebooks_are_not(self):
        for number in range(5):
            self.write(f"table{number}.csv", "needle,1\n" * 30_000)
        self.write("book.ipynb", "needle\n" * 40_000)
        output = await self.grep("needle")
        self.assertEqual(self.shown_files(output), ["book.ipynb"])
        self.assertIn("Too large to search: 5 files (.csv)", output)
        self.assertIn("30,000", await self.grep("needle", path="table1.csv"))

    def shown_lines(self, output: str) -> str:
        return "\n".join(re.findall(r"^ +\d+\| (.*)$", output, re.MULTILINE))
