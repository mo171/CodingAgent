import sqlite3
from unittest import mock

from codeindex.indexer import CodeIndex
from prompts.system import get_system_prompt
from tests.helpers import AgentTestCase, text, tool_call
from tools.registry import create_default_registry

DETECTOR = '''"""Finds repetitions."""

LIMIT = 3


class LoopDetector:
    def __init__(self):
        self.history = []

    def check(self, size: int) -> bool:
        # Compare the newest actions
        newest = self.history[-size:]
        unrelated = 1
        unrelated = 2
        unrelated = 3
        return len(set(newest)) == 1


def helper():
    pass
'''


class CodeToolTestCase(AgentTestCase):
    def write(self, path: str, code: str) -> None:
        file = self.cwd / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(code, encoding="utf-8")


class SearchCodeTests(CodeToolTestCase):
    async def test_shows_where_and_a_few_lines(self):
        self.write("src/detector.py", DETECTOR)
        result = await self.invoke("search_code", {"query": "compare newest actions"})

        self.assertTrue(result.success, result.error)
        self.assertEqual(
            result.output,
            "src/detector.py:10-16  method LoopDetector.check\n"
            "  10| def check(self, size: int) -> bool:\n"
            "  11|     # Compare the newest actions\n"
            "  12|     newest = self.history[-size:]\n"
            "  ...\n"
            "  16|     return len(set(newest)) == 1",
        )
        self.assertEqual(result.metadata["results"], 1)

    async def test_nothing_found_suggests_what_to_do(self):
        self.write("a.py", "def run():\n    pass\n")
        result = await self.invoke("search_code", {"query": "zebra"})
        self.assertTrue(result.success)
        self.assertIn("No code found", result.output)
        self.assertIn("grep", result.output)

    async def test_long_code_gives_a_short_answer(self):
        body = "".join(f"    needle = '{'x' * 300}{n}'\n" for n in range(200))
        for number in range(20):
            self.write(f"{number}.py", f"def needle{number}():\n{body}")
        result = await self.invoke("search_code", {"query": "needle", "limit": 20})
        self.assertLess(len(result.output), 30_000)

    async def test_paths(self):
        self.write("src/a.py", "def run():\n    pass\n")
        self.write("lib/b.py", "def run():\n    pass\n")

        inside = await self.invoke("search_code", {"query": "run", "path": "src"})
        missing = await self.invoke("search_code", {"query": "run", "path": "nope"})
        outside = await self.invoke("search_code", {"query": "run", "path": ".."})

        self.assertEqual(inside.metadata["results"], 1)
        self.assertIn("does not exist", missing.error)
        self.assertIn("outside the working directory", outside.error)

    async def test_a_failing_index_points_to_grep(self):
        for error in (sqlite3.OperationalError("locked"), PermissionError("no")):
            with (
                self.subTest(error),
                mock.patch.object(CodeIndex, "search", side_effect=error),
            ):
                result = await self.invoke("search_code", {"query": "run"})
                self.assertFalse(result.success)
                self.assertIn("grep", result.error)

    async def test_missing_parser_packages_point_to_grep(self):
        with mock.patch.dict("sys.modules", {"codeindex.indexer": None}):
            result = await self.invoke("search_code", {"query": "run"})
        self.assertIn("requirements.txt", result.error)
        self.assertIn("grep", result.error)


class CodeOutlineTests(CodeToolTestCase):
    async def test_a_file(self):
        self.write("src/detector.py", DETECTOR)
        result = await self.invoke("code_outline", {"path": "src/detector.py"})
        self.assertEqual(
            result.output,
            "src/detector.py (20 lines)\n"
            "  6-16  class LoopDetector\n"
            "    7-8  def __init__(self)\n"
            "    10-16  def check(self, size: int) -> bool\n"
            "  19-20  def helper()",
        )

    async def test_a_folder(self):
        self.write("src/detector.py", DETECTOR)
        self.write("src/inner/b.py", "def _private(): pass\ndef two(): pass\n")
        self.write("main.py", "print(1)\n")

        result = await self.invoke("code_outline", {})

        self.assertEqual(
            result.output,
            "main.py\n"
            "src/detector.py: LoopDetector, helper\n"
            "src/inner/b.py: two, _private",
        )

    async def test_a_large_folder_stays_short(self):
        for folder in range(30):
            for number in range(30):
                self.write(
                    f"package{folder}/module{number}.py",
                    "".join(f"def function{n}(): pass\n" for n in range(20)),
                )
        whole = await self.invoke("code_outline", {})
        part = await self.invoke("code_outline", {"path": "package7"})

        self.assertLess(len(whole.output), 5_500)
        self.assertIn("package7/ (30 files)", whole.output)
        self.assertIn("pass a folder", whole.output)
        self.assertLess(len(part.output), 4_500)
        self.assertIn("package7/module3.py: function0", part.output)

    async def test_a_huge_file_is_cut(self):
        self.write("a.py", "".join(f"def function{n}(): pass\n" for n in range(5000)))
        result = await self.invoke("code_outline", {"path": "a.py"})
        self.assertTrue(result.truncated)
        self.assertLess(len(result.output), 31_000)

    async def test_files_without_an_outline(self):
        self.write("a.lua", "local x = 1\n")
        self.write("empty.py", "x = 1\n")
        other = await self.invoke("code_outline", {"path": "a.lua"})
        empty = await self.invoke("code_outline", {"path": "empty.py"})
        self.assertIn("read_file", other.error)
        self.assertIn("no functions or classes", empty.output)

    async def test_works_outside_the_working_directory(self):
        (self.data / "x.py").write_text("def run(): pass\n", encoding="utf-8")
        result = await self.invoke("code_outline", {"path": str(self.data / "x.py")})
        self.assertIn("def run()", result.output)


class WiringTests(CodeToolTestCase):
    NAMES = {"search_code", "code_outline"}

    def names(self, config) -> set[str]:
        return {tool.name for tool in create_default_registry(config).get_tools()}

    def test_can_be_turned_off(self):
        self.assertLessEqual(self.NAMES, self.names(self.config()))
        off = self.config(code_index={"enabled": False})
        self.assertFalse(self.NAMES & self.names(off))

    def test_the_prompt_explains_only_tools_that_exist(self):
        for enabled in (True, False):
            config = self.config(code_index={"enabled": enabled})
            tools = create_default_registry(config).get_tools()
            prompt = get_system_prompt(config, None, tools)
            with self.subTest(enabled=enabled):
                self.assertEqual("`code_outline`" in prompt, enabled)
                self.assertEqual("search_code" in prompt, enabled)
                self.assertIn("`grep` several likely words at once", prompt)

    def test_the_prompt_does_not_send_searches_to_the_shell(self):
        config = self.config()
        tools = create_default_registry(config).get_tools()
        prompt = get_system_prompt(config, None, tools)
        self.assertNotIn("prefer using `rg`", prompt)
        self.assertIn("not `rg`, `grep` or `find` in the shell", prompt)

    async def test_reading_needs_no_approval(self):
        self.write("a.py", "def run():\n    pass\n")
        config = self.config(approval="never")
        for name, params in (("search_code", {"query": "run"}), ("code_outline", {})):
            result = await self.invoke(name, params, config=config, answer=False)
            self.assertTrue(result.success, result.error)
            self.assertEqual(self.questions, [])

    async def test_the_agent_finds_a_change_it_just_made(self):
        self.write("a.py", "def old():\n    pass\n")
        _, _, messages = await self.run_agent(
            [
                [tool_call("search_code", {"query": "old"}, id="1")],
                [
                    tool_call(
                        "edit",
                        {"path": "a.py", "old_string": "old", "new_string": "fresh"},
                        id="2",
                    )
                ],
                [tool_call("search_code", {"query": "fresh"}, id="3")],
                [text("done")],
            ]
        )
        answers = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertIn("function old", answers[0])
        self.assertIn("function fresh", answers[2])
