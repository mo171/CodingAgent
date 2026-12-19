from unittest import mock

from tests.test_files import FileTestCase

DETECTOR = """class LoopDetector:
    def check(self):
        return 1

    def clear(self):
        pass


class Other:
    def clear(self):
        return 2
"""


class ReadSymbolTests(FileTestCase):
    async def read(self, **params):
        return await self.invoke("read_file", {"path": "a.py", **params})

    async def test_reads_only_that_function(self):
        self.write("a.py", DETECTOR)
        for name in ("LoopDetector.check", "check", "loopdetector.CHECK"):
            with self.subTest(name):
                result = await self.read(symbol=name)
                self.assertEqual(
                    result.output,
                    "Showing lines 2-3 of 11\n\n"
                    "     2|    def check(self):\n"
                    "     3|        return 1",
                )

    async def test_a_name_that_exists_twice_shows_both(self):
        self.write("a.py", DETECTOR)
        result = await self.read(symbol="clear")
        self.assertIn("Showing lines 5-6, 10-11 of 11", result.output)
        self.assertIn("     6|        pass\n\n    10|    def clear", result.output)

    async def test_a_name_that_exists_very_often_is_listed(self):
        self.write("a.py", "".join(f"class A{n}:\n  def run(self):\n    pass\n" for n in range(9)))
        result = await self.read(symbol="run")
        self.assertIn("9 definitions", result.error)
        self.assertIn("A7.run (23-24)", result.error)

    async def test_a_wrong_name_gets_suggestions(self):
        self.write("a.py", DETECTOR)
        result = await self.read(symbol="LoopDetector.chek")
        self.assertFalse(result.success)
        self.assertIn("LoopDetector.check", result.error)

    async def test_files_without_symbols(self):
        self.write("a.yml", "a: 1\n")
        result = await self.read(path="a.yml", symbol="a")
        self.assertIn("offset and limit", result.error)

    async def test_without_the_parser_packages(self):
        self.write("a.py", DETECTOR)
        with mock.patch.dict("sys.modules", {"codeindex.parser": None}):
            result = await self.read(symbol="check")
            whole = await self.read()
        self.assertIn("offset and limit", result.error)
        self.assertTrue(whole.success)


class LargeFileTests(FileTestCase):
    def setUp(self):
        super().setUp()
        self.functions = "".join(
            f"def step{number}(value):\n" + "    value = value + 1\n" * 20
            for number in range(60)
        )

    async def test_a_large_file_is_outlined_first(self):
        self.write("a.py", self.functions)
        result = await self.invoke("read_file", {"path": "a.py"})

        self.assertTrue(result.success)
        self.assertTrue(result.truncated)
        self.assertIn("a.py (1,260 lines)", result.output)
        self.assertIn("  22-42  def step1(value)", result.output)
        self.assertIn("symbol", result.output)
        self.assertNotIn("value = value", result.output)

    async def test_a_part_or_everything_can_still_be_read(self):
        self.write("a.py", self.functions)
        part = await self.invoke("read_file", {"path": "a.py", "offset": 22, "limit": 2})
        everything = await self.invoke("read_file", {"path": "a.py", "limit": 5000})
        rest = await self.invoke("read_file", {"path": "a.py", "offset": 1200})

        self.assertIn("    22|def step1(value):", part.output)
        self.assertIn("  1260|", everything.output)
        self.assertIn("  1260|", rest.output)

    async def test_small_files_and_other_files_are_read_as_before(self):
        self.write("a.py", DETECTOR)
        self.write("b.txt", self.functions)
        self.write("data.py", "VALUES = [\n" + "    'some value',\n" * 3000 + "]\n")
        small = await self.invoke("read_file", {"path": "a.py"})
        text = await self.invoke("read_file", {"path": "b.txt"})
        no_functions = await self.invoke("read_file", {"path": "data.py"})

        self.assertIn("     1|class LoopDetector:", small.output)
        self.assertIn("  1260|", text.output)
        self.assertIn("     2|    'some value',", no_functions.output)
