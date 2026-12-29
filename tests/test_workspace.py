import asyncio
import gc
import json
import os
import random
import sys
import tempfile
import unittest
import warnings
from unittest import mock

from hooks.hook_system import HookSystem
from tests.helpers import full_response, text, tool_call
from tests.test_files import FileTestCase
from tools.registry import create_default_registry
from utils.paths import resolve_path
from workspace import command
from workspace.match import find_matches, show_difference, show_nearest
from workspace.syntax import check_syntax, find_new_error
from workspace.workspace import Workspace

PYTHON = f'"{sys.executable}"'


class SessionTestCase(FileTestCase):
    """Several tools in one session, as the agent uses them."""

    def setUp(self):
        super().setUp()
        self.settings = self.config()
        self.registry = create_default_registry(self.settings)

    async def use(self, name, **params):
        hooks = HookSystem(self.settings)
        return await self.registry.invoke(name, params, self.cwd, hooks, None)

    def content(self, path: str) -> str:
        return (self.cwd / path).read_text("utf-8")


class SeenTests(SessionTestCase):
    async def test_a_part_is_enough_to_edit_but_not_to_replace_everything(self):
        self.write("a.txt", "one\ntwo\nthree\n")
        await self.use("read_file", path="a.txt", limit=1)

        refused = await self.use("write_file", path="a.txt", content="new")
        self.assertIn("only a part", refused.error)
        self.assertEqual(self.content("a.txt"), "one\ntwo\nthree\n")

        edit = await self.use("edit", path="a.txt", old_string="two", new_string="2")
        self.assertTrue(edit.success, edit.error)

    async def test_an_edit_does_not_make_the_rest_known(self):
        self.write("a.txt", "one\ntwo\nthree\n")
        await self.use("read_file", path="a.txt", limit=1)
        await self.use("edit", path="a.txt", old_string="one", new_string="1")
        refused = await self.use("write_file", path="a.txt", content="new")
        self.assertIn("only a part", refused.error)

    async def test_several_parts_make_a_whole(self):
        self.write("a.txt", "one\ntwo\nthree\n")
        await self.use("read_file", path="a.txt", limit=1)
        await self.use("read_file", path="a.txt", offset=2)
        result = await self.use("write_file", path="a.txt", content="new")
        self.assertTrue(result.success, result.error)

    async def test_a_new_or_empty_file_needs_no_reading(self):
        self.write("empty.txt", "")
        for path in ("new.txt", "empty.txt"):
            for content in ("one", "two"):  # and it knows what it wrote itself
                result = await self.use("write_file", path=path, content=content)
                self.assertTrue(result.success, result.error)

    async def test_edits_in_a_row_need_no_reading_in_between(self):
        self.write("a.txt", "a b c\n")
        await self.use("read_file", path="a.txt")
        for old, new in (("a", "1"), ("b", "2")):
            result = await self.use("edit", path="a.txt", old_string=old, new_string=new)
            self.assertTrue(result.success, result.error)
        self.assertEqual(self.content("a.txt"), "1 2 c\n")
        result = await self.use("write_file", path="a.txt", content="all")
        self.assertTrue(result.success, result.error)

    async def test_what_a_command_changed_must_be_read_again(self):
        self.write("a.txt", "a\n")
        await self.use("read_file", path="a.txt")
        await self.use("shell", command="echo b> a.txt")
        result = await self.use("edit", path="a.txt", old_string="b", new_string="c")
        self.assertIn("has changed since", result.error)

    async def test_nobody_is_asked_about_an_edit_that_cannot_work(self):
        self.write("a.txt", "a\n")
        result = await self.invoke(
            "edit",
            {"path": "a.txt", "old_string": "zzz", "new_string": "b"},
            answer=True,
        )
        self.assertFalse(result.success)
        self.assertEqual(self.questions, [])


class MatchTests(unittest.TestCase):
    def apply(self, content, old, new):
        matches = find_matches(content, old, new)
        if len(matches) != 1:
            return len(matches)
        match = matches[0]
        return content[: match.start] + match.new + content[match.end :]

    def test_places(self):
        code = "class A:\n    def f(self):\n        return 1\n\n    x = 2\n"
        cases = {
            "exact": ("return 1", "return 2", code.replace("return 1", "return 2")),
            "trailing spaces": (
                "    def f(self):   \n        return 1\n",
                "    def f(self):\n        return 3\n",
                code.replace("return 1", "return 3"),
            ),
            "too little indentation": (
                "def f(self):\n    return 1",
                "def f(self):\n    y = 0\n\n    return y",
                code.replace("return 1", "y = 0\n\n        return y"),
            ),
            "too much indentation": (
                "        def f(self):\n            return 1",
                "        def g(self):\n            return 1",
                code.replace("def f", "def g"),
            ),
            "line numbers": (
                "     2|    def f(self):\n     3|        return 1",
                "     2|    def f(self):\n     3|        return 9",
                code.replace("return 1", "return 9"),
            ),
            "one space too little on each line": (
                "class A:\n   def f(self):\n       return 1",
                "class A:\n   def f(self):\n       if 1:\n           return 3",
                code.replace("return 1", "if 1:\n            return 3"),
            ),
            "half of the indentation": (
                "class A:\n  def f(self):\n    return 1",
                "class A:\n  def f(self):\n    if 1:\n      return 3",
                code.replace("return 1", "if 1:\n            return 3"),
            ),
            "a tab for each level": (
                "class A:\n\tdef f(self):\n\t\treturn 1",
                "class A:\n\tdef f(self):\n\t\tif 1:\n\t\t\treturn 3",
                code.replace("return 1", "if 1:\n            return 3"),
            ),
            "a space before what is not indented": (
                " class A:\n    def f(self):",
                "class B:\n    def f(self):",
                code.replace("class A", "class B"),
            ),
            "one indentation that means two": (
                "    def f(self):\n    return 1",
                "x",
                0,
            ),
            "a new indentation that could mean two": (
                "class A:\n  def f(self):",
                "class A:\n  def f(self):\n    pass",
                0,
            ),
            "other text": ("def f(self):\n    return 7", "x", 0),
            "only spaces": ("   \n  ", "x", 0),
        }
        for name, (old, new, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.apply(code, old, new), expected)

    def test_two_places_are_never_guessed(self):
        code = "if a:\n    go()\n    end()\nif b:\n    go()\n    end()\n"
        self.assertEqual(self.apply(code, "go()\nend()", "stop()"), 2)
        # Also if it is clear for only one of them how to indent the new text.
        code = "if a:\n    go()\nif a:\n   go()\n"
        self.assertEqual(self.apply(code, "if a:\n  go()", "if a:\n  if b:\n   end()"), 0)

    def test_lines_that_are_only_indented_wrongly_are_always_found(self):
        """Any code, any wrong indentation that keeps the levels apart. What is then
        written is what was meant, or nothing."""
        choose = random.Random(7)
        for _ in range(400):
            size = choose.choice((2, 4, 8))
            levels = [0]
            while len(levels) < 6:
                levels.append(choose.randint(0, levels[-1] + 1))
            code = "\n".join(" " * size * n + f"line{i}" for i, n in enumerate(levels))
            lost = choose.randint(0, size - 1)
            wrong = lambda n: " " * max(0, size * n - lost)
            old = "\n".join(wrong(n) + f"line{i}" for i, n in enumerate(levels))
            deeper = levels[-1] + choose.randint(0, 1)
            result = self.apply(code, old, f"{old}\n{wrong(deeper)}new")
            meant = f"{code}\n{' ' * size * deeper}new"
            if old in code:
                continue  # nothing is wrong, or it cannot be seen
            with self.subTest(code=code, old=old, deeper=deeper):
                if deeper in levels:
                    self.assertEqual(result, meant)
                else:
                    self.assertIn(result, (meant, 0))

    def test_levels_that_the_file_does_not_have_are_no_match(self):
        self.assertEqual(self.apply("a\nb\n", "a\n  b", "x"), 0)
        self.assertEqual(self.apply("  a\nb\n", "a\n  b", "x"), 0)

    def test_the_last_line_without_a_line_break(self):
        self.assertEqual(self.apply("a\n  b", "b\n", "c\n"), "a\n  c\n")
        self.assertEqual(self.apply("a\n  b  ", "  b", "  c"), "a\n  c  ")

    def test_a_miss_names_the_lines_that_differ(self):
        code = 'a = 1\nRULE = r"[;&]|\\$\\("\nb = 2\nc = 3\n'
        shown = show_difference(code, 'a = 1\nRULE = r"[;&]|\\$("\nb = 2')
        self.assertIn('yours: RULE = r"[;&]|\\$("', shown)
        self.assertIn('file:  RULE = r"[;&]|\\$\\("', shown)
        self.assertNotIn("a = 1", shown)
        self.assertIsNone(show_difference(code, "a = 1\nb = 2"))  # each line is there
        self.assertIsNone(show_difference("abc", "xyz"))

    def test_the_nearest_place_is_shown(self):
        code = "\n".join(f"line {number}" for number in range(50))
        shown = show_nearest(code, "line 20\nline 21 changed\nline 22")
        self.assertIn("    22|line 21", shown)
        self.assertNotIn("line 40", shown)
        self.assertIn("|def compute", show_nearest("x\ndef compute(a):\n", "compute(b)"))
        self.assertIsNone(show_nearest("abc", "xyz"))


class EditTests(SessionTestCase):
    async def test_the_result_shows_the_place_as_it_is_now(self):
        self.write("a.py", "def f():\n    return 1\n\n\nx = 1\n")
        await self.use("read_file", path="a.py")
        result = await self.use(
            "edit", path="a.py", old_string="def f():\n    return 2", new_string="x"
        )
        self.assertIn("     2|    return 1", result.error)

        result = await self.use(
            "edit", path="a.py", old_string="return 1", new_string="y = 1\n    return y"
        )
        self.assertIn("     3|    return y", result.output)

    async def test_replace_all_needs_an_exact_text(self):
        self.write("a.txt", "  a\n  b\n  a\n  b\n")
        await self.use("read_file", path="a.txt")
        change = {"path": "a.txt", "old_string": "a\nb", "new_string": "c"}
        result = await self.use("edit", **change, replace_all=True)
        self.assertIn("2 times", result.error)

    async def test_what_is_approved_is_what_happens(self):
        self.write("a.txt", "  one\n  two\n")
        params = {"path": "a.txt", "old_string": "one\ntwo", "new_string": "1\n2"}
        result = await self.invoke("edit", params, answer=True)
        self.assertTrue(result.success, result.error)
        self.assertEqual(result.diff.new_content, "  1\n  2\n")
        self.assertEqual(self.content("a.txt"), "  1\n  2\n")

    async def test_a_byte_order_mark_is_kept(self):
        (self.cwd / "a.txt").write_bytes(b"\xef\xbb\xbfone\r\n")
        await self.invoke(
            "edit", {"path": "a.txt", "old_string": "one", "new_string": "two"}
        )
        self.assertEqual((self.cwd / "a.txt").read_bytes(), b"\xef\xbb\xbftwo\r\n")


class SyntaxTests(unittest.TestCase):
    def test_languages(self):
        cases = {
            "a.py": ("x = 1\n", "def f():\nreturn 1\n", "line 2"),
            "a.json": ('{"a": 1}', '{\n"a": 1,}', "line 2"),
            "a.toml": ("a = 1\n", "a = \n", ""),
            "a.js": ("let a = 1;\n", "let a = 1;\nfunction (", "line 2"),
            "a.ts": ("let a: number = 1;\n", "let a: = ;\n", "line 1"),
            "a.go": ("package a\n", "package a\nfunc f( {\n", "line 2"),
        }
        for name, (good, bad, place) in cases.items():
            with self.subTest(name):
                self.assertIsNone(check_syntax(name, good))
                self.assertIn(place, check_syntax(name, bad) or "nothing found")
        self.assertIsNone(check_syntax("a.unknown", "(("))

    def test_only_new_errors_count(self):
        self.assertIsNone(find_new_error("a.py", "{{ x }} = (", "{{ y }} = ("))
        self.assertIn("line 1", find_new_error("a.py", "x = 1", "x = ("))
        self.assertIn("line 1", find_new_error("a.py", None, "x = ("))


class CommandTests(SessionTestCase):
    async def test_changes_by_a_command_are_noticed(self):
        self.write("same.txt", "x")
        self.write("gone.txt", "x")
        self.write("a.py", "x = 1\n")
        self.write(
            "change.py",
            "import os\nopen('a.py', 'w').write('x = (')\n"
            "open('new.txt', 'w').close()\nos.remove('gone.txt')\n",
        )
        result = await self.use("shell", command=f"{PYTHON} change.py")
        shown = result.to_model_output()
        # In a fixed order, whatever the disk says.
        self.assertIn("changed by this command: a.py, new.txt", shown)
        self.assertIn("deleted by this command: gone.txt", shown)
        self.assertIn("Syntax error in a.py, line 1", shown)
        self.assertNotIn("same.txt", shown)

    async def test_a_command_that_changes_nothing_says_nothing(self):
        self.write("a.py", "x = (")
        result = await self.use("shell", command="echo hi")
        self.assertEqual((result.output, result.notes), ("hi", []))

    @unittest.skipUnless(command.get_shell().posix, "needs bash")
    async def test_the_shell_gets_exactly_what_was_written(self):
        choose = random.Random(3)
        letters = list("ab \"'\\\\$`*?[]{}()<>|&;!#~%^=\n\té€")
        for _ in range(25):
            text = "".join(choose.choice(letters) for _ in range(30))
            quoted = text.replace("'", "'\\''")
            work = f"printf %s '{quoted}'"
            result = await command.run_command(work, self.cwd, dict(os.environ), 30)
            self.assertEqual(result.stdout, text)

    async def test_a_command_has_no_input(self):
        """Not even the rest of the command."""
        read = f"{PYTHON} -c \"import sys; print(len(sys.stdin.read()))\""
        result = await self.use("shell", command=f"{read} && echo more")
        self.assertEqual(result.output.split(), ["0", "more"])

    @unittest.skipUnless(sys.platform == "win32", "elsewhere it is a name like others")
    async def test_nul_does_not_become_a_file(self):
        for text in ("echo a 2>nul", "echo a 2> NUL", "echo a >nul 2>&1 && echo a"):
            result = await self.use("shell", command=text)
            self.assertEqual((result.output, result.notes), ("a", []), text)
        self.assertNotIn("nul", os.listdir(self.cwd))
        result = await self.use("shell", command="echo 'a >nul'")
        self.assertEqual(result.output, "a >nul")

    @unittest.skipUnless(command.get_shell().can_report_pipes, "needs bash")
    async def test_a_failure_before_a_pipe_counts(self):
        self.write("bad.py", "print('one\\ntwo')\nraise SystemExit(3)")
        self.write("long.py", "print('x\\n' * 200_000)")
        cases = {
            f"{PYTHON} bad.py | tail -1": 3,
            f"{PYTHON} bad.py 2>&1 | grep two | cat": 3,
            f"{PYTHON} long.py | head -2": 0,  # it stops reading, which is no failure
            f"{PYTHON} long.py | grep -m1 x": 0,
            f"{PYTHON} long.py | tail -2": 0,
        }
        for text, code in cases.items():
            result = await self.use("shell", command=text)
            self.assertEqual((result.exit_code, result.success), (code, code == 0), text)

    async def test_a_timeout_stops_what_is_behind_a_pipe(self):
        self.write("slow.py", "import time\ntime.sleep(6)\nopen('late.txt', 'w').close()")
        result = await self.use("shell", command=f"{PYTHON} slow.py | sort", timeout=2)
        self.assertIn("timed out", result.error)
        await asyncio.sleep(5)
        self.assertFalse((self.cwd / "late.txt").exists())

    @unittest.skipUnless(sys.platform == "win32", "cmd.exe")
    async def test_without_git_bash(self):
        command.get_shell.cache_clear()
        self.addCleanup(command.get_shell.cache_clear)
        with mock.patch.object(command, "_find_git_bash", return_value=None):
            result = await self.use("shell", command="echo %OS%")
            self.assertEqual(result.output, "Windows_NT")
            text = f'{PYTHON} -c "\nopen(\'x.txt\', \'w\')\n"'
            result = await self.invoke("shell", {"command": text}, answer=True)
            self.assertIn("only the first line", result.error)
            self.assertEqual(self.questions, [])

    @unittest.skipUnless(
        sys.platform == "win32" and sys.prefix != sys.base_prefix, "needs a venv on Windows"
    )
    async def test_python3_is_the_one_of_the_virtual_environment(self):
        """As on other systems. Windows finds one without the packages of the project."""
        env = dict(os.environ)
        env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env["PATH"]
        show = "-c 'import sys; print(sys.prefix)'"
        for text in (f"python3 {show}", f"echo x | xargs -I% bash -c \"python3 {show}\""):
            result = await command.run_command(text, self.cwd, env, 30)
            self.assertEqual(result.stdout.strip().lower(), sys.prefix.lower(), text)

    @unittest.skipUnless(sys.platform == "win32", "elsewhere there is only one /tmp")
    async def test_all_tools_mean_the_same_tmp(self):
        """Also if Python has another folder for such files than bash."""
        name = f"agent-{os.getpid()}.txt"
        with mock.patch.object(tempfile, "tempdir", str(self.cwd)):
            result = await self.use("shell", command=f"echo from bash > /tmp/{name}")
            self.assertTrue(result.success, result.error)
            place = resolve_path(self.cwd, f"/tmp/{name}")
        self.addCleanup(place.unlink, missing_ok=True)
        self.assertEqual(place.read_text().strip(), "from bash")

    @unittest.skipUnless(sys.platform == "win32", "Windows")
    def test_the_bash_of_wsl_is_not_taken(self):
        found = {"bash": "C:/Windows/System32/bash.exe", "git": None}
        with mock.patch.object(command.shutil, "which", found.get):
            with mock.patch.dict(os.environ, {"ProgramFiles": "x", "LOCALAPPDATA": "x"}):
                self.assertIsNone(command._find_git_bash())

    async def test_too_many_files_are_not_watched(self):
        self.write("a.txt", "x")
        with mock.patch("workspace.workspace.MAX_WATCHED_FILES", 0):
            space = Workspace(self.settings)
            _, changes = await space.run("echo hi> b.txt", self.cwd, dict(os.environ), 30)
        self.assertFalse(changes.known)

    async def test_everything_a_long_command_printed_is_kept_for_the_file(self):
        self.write("noisy.py", "for n in range(9000): print('line', n)")
        result = await self.use("shell", command=f"{PYTHON} noisy.py")
        self.assertNotIn("line 4500\n", result.output)
        self.assertIn("line 4500\n", result.full_output.replace("\r", ""))

    async def test_endless_output_does_not_fill_the_memory(self):
        self.write("noisy.py", "print('FIRST')\nfor _ in range(300): print('x' * 999)\nprint('LAST')")
        with mock.patch.object(command, "MAX_CAPTURED_BYTES", 20_000):
            result = await self.use("shell", command=f"{PYTHON} noisy.py")
        self.assertLess(len(result.output), 21_000)
        self.assertTrue(result.output.startswith("FIRST"))
        self.assertTrue(result.output.endswith("LAST"))
        self.assertIn("bytes left out", result.output)

    async def test_something_left_running_does_not_block(self):
        self.write(
            "wait.py",  # until the test is over, and not for ever if it breaks off
            "import pathlib, time\n"
            "end = time.monotonic() + 60\n"
            "while time.monotonic() < end and not pathlib.Path('stop').exists():\n"
            "    time.sleep(0.1)\n"
            "pathlib.Path('stopped').touch()\n",
        )
        self.write(
            "start.py",
            "import subprocess, sys\n"
            "subprocess.Popen([sys.executable, 'wait.py'])\n"
            "print('started')",
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = await self.use("shell", command=f"{PYTHON} start.py")
            gc.collect()
        self.assertEqual([str(w.message) for w in caught if "unclosed" in str(w)], [])
        self.assertFalse((self.cwd / "stopped").exists(), "the command waited for it")
        self.assertIn("started", result.output)
        self.assertIn("still running", result.to_model_output())
        self.write("stop", "")  # it must not hold the folder when the test ends
        for _ in range(300):
            if (self.cwd / "stopped").exists():
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.3)


class InstructionTests(SessionTestCase):
    async def test_each_folder_once_and_outer_ones_first(self):
        self.write("AGENTS.md", "ROOT")
        self.write("a/AGENTS.md", "RULE-A")
        self.write("a/b/AGENTS.md", "RULE-B")
        self.write("a/b/x.py", "x = 1\n")
        self.write("a/y.py", "y = 1\n")

        first = (await self.use("read_file", path="a/b/x.py")).to_model_output()
        self.assertLess(first.index("RULE-A"), first.index("RULE-B"))
        self.assertNotIn("ROOT", first)  # is in the system prompt
        self.assertEqual((await self.use("read_file", path="a/y.py")).notes, [])

        self.registry.workspace.forget_instructions()
        self.assertEqual(len((await self.use("read_file", path="a/y.py")).notes), 1)

    async def test_they_come_back_when_they_are_no_longer_shown(self):
        self.write("a/AGENTS.md", "THE-RULE")
        self.write("a/x.txt", "x\n")
        self.write("big.txt", "some words\n" * 4_000)
        read = [tool_call("read_file", {"path": "a/x.txt"})]
        fillers = {
            "cleared": [tool_call("read_file", {"path": "big.txt"})],
            "summarised": [text("word " * 5_000), tool_call("list_dir")],
        }
        config = self.config(model={"context_window": 24_000})
        for name, filler in fillers.items():
            with self.subTest(name):
                replies = iter([read, filler, filler, filler, filler, read, [text("Done")]])

                def answer(request):
                    if "tools" not in request:
                        return full_response("SUMMARY")
                    return next(replies)

                _, model, _ = await self.run_agent(answer, config=config)
                shown = [
                    "THE-RULE" in json.dumps(request["messages"])
                    for request in model.requests
                    if "tools" in request
                ]
                self.assertFalse(shown[-2], "it was there all the time")
                self.assertTrue(shown[-1])

    async def test_they_come_with_a_new_file_too(self):
        self.write("a/AGENTS.md", "RULE-A")
        result = await self.use("write_file", path="a/new.txt", content="x")
        self.assertIn("RULE-A", result.to_model_output())

    async def test_reading_the_instructions_does_not_show_them_twice(self):
        self.write("a/AGENTS.md", "RULE-A")
        result = await self.use("read_file", path="a/AGENTS.md")
        self.assertEqual(result.to_model_output().count("RULE-A"), 1)

    async def test_not_outside_the_project(self):
        (self.root / "AGENTS.md").write_text("OUTSIDE")
        (self.root / "x.txt").write_text("x")
        result = await self.use("read_file", path="../x.txt")
        self.assertEqual(result.notes, [])
