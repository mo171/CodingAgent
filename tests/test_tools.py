import asyncio
from pathlib import Path
import re
import sys
import time
from unittest import mock

from pydantic import BaseModel

from agent.agent import Agent
from agent.session import Session
from tests.helpers import AgentTestCase, text
from tools.base import Tool, ToolResult
from tools.builtin.grep import GrepTool
from utils.text import truncate_middle

PYTHON = f'"{sys.executable}"'


class FileToolTests(AgentTestCase):
    async def test_reading_a_very_large_file_is_truncated(self):
        lines = "\n".join(f"line {number} " + "word " * 20 for number in range(3000))
        (self.cwd / "big.txt").write_text(lines, encoding="utf-8")

        result = await self.invoke("read_file", {"path": "big.txt"})

        self.assertTrue(result.success, result.error)
        self.assertTrue(result.truncated)

        # It says how far it came, so that the rest can be read as well.
        end = result.metadata["shown_end"]
        self.assertIn(f"Showing lines 1-{end} of 3000", result.output)
        self.assertIn(f"{end}|line {end - 1} word", result.output)
        self.assertTrue(result.output.endswith(f"Go on with offset={end + 1}]"))

        rest = await self.invoke("read_file", {"path": "big.txt", "offset": end + 1})
        self.assertIn(f"{end + 1}|line {end} word", rest.output)

    async def test_a_very_long_line_does_not_fill_everything(self):
        (self.cwd / "a.txt").write_text("x" * 100_000 + "\nnext line", encoding="utf-8")
        result = await self.invoke("read_file", {"path": "a.txt"})
        self.assertLess(len(result.output), 10_000)
        self.assertIn("next line", result.output)

    async def test_reading_past_the_end_explains_the_problem(self):
        (self.cwd / "a.txt").write_text("one\ntwo", encoding="utf-8")
        result = await self.invoke("read_file", {"path": "a.txt", "offset": 9})
        self.assertIn("has 2 lines", result.error)

    async def test_edit_keeps_line_endings(self):
        for ending in (b"\n", b"\r\n"):
            with self.subTest(ending):
                path = self.cwd / "a.txt"
                path.write_bytes(ending.join([b"a", b"b", b"c", b""]))
                result = await self.invoke(
                    "edit",
                    {"path": "a.txt", "old_string": "a\nb", "new_string": "A\nB"},
                )
                self.assertTrue(result.success, result.error)
                self.assertEqual(path.read_bytes(), ending.join([b"A", b"B", b"c", b""]))

    async def test_write_keeps_line_endings_of_an_existing_file(self):
        (self.cwd / "a.txt").write_bytes(b"old\r\n")
        await self.invoke("write_file", {"path": "a.txt", "content": "new\n"})
        await self.invoke("write_file", {"path": "b.txt", "content": "new\n"})
        self.assertEqual((self.cwd / "a.txt").read_bytes(), b"new\r\n")
        self.assertEqual((self.cwd / "b.txt").read_bytes(), b"new\n")

    async def test_new_files_are_written_exactly_as_given(self):
        content = "@echo off\r\necho hi\r\n"
        await self.invoke("write_file", {"path": "a.bat", "content": content})
        self.assertEqual((self.cwd / "a.bat").read_bytes(), content.encode())

    async def test_one_odd_line_ending_does_not_change_the_others(self):
        (self.cwd / "a.txt").write_bytes(b"a\nb\r\nc\nd\n")
        await self.invoke(
            "edit", {"path": "a.txt", "old_string": "a", "new_string": "A"}
        )
        self.assertEqual((self.cwd / "a.txt").read_bytes(), b"A\nb\nc\nd\n")

    async def test_files_that_cannot_be_edited_give_an_error(self):
        (self.cwd / "image.png").write_bytes(b"a\0b")
        (self.cwd / "latin.txt").write_bytes(b"caf\xe9 a")
        for path in ("image.png", "."):
            with self.subTest(path):
                result = await self.invoke(
                    "edit",
                    {"path": path, "old_string": "a", "new_string": "b"},
                    answer=True,
                )
                self.assertFalse(result.success)

        # Its encoding is kept, and what does not exist in it is an error.
        change = {"path": "latin.txt", "old_string": "a", "new_string": "\u20ac"}
        result = await self.invoke("edit", {**change, "old_string": " a"})
        self.assertIn("latin-1", result.error)
        await self.invoke("edit", {**change, "old_string": " a", "new_string": "!"})
        self.assertEqual((self.cwd / "latin.txt").read_bytes(), b"caf\xe9!")


class SearchToolTests(AgentTestCase):
    async def test_grep_outside_the_working_directory(self):
        (self.data / "a.txt").write_text("needle", encoding="utf-8")
        result = await self.invoke("grep", {"pattern": "needle", "path": str(self.data)})
        self.assertIn("1| needle", result.output)

    async def test_grep_output_is_limited(self):
        (self.cwd / "a.txt").write_text("needle\n" * 2000, encoding="utf-8")
        (self.cwd / "b.txt").write_text("needle" + "x" * 5000, encoding="utf-8")

        many = await self.invoke("grep", {"pattern": "needle", "path": "a.txt"})
        long_line = await self.invoke("grep", {"pattern": "needle", "path": "b.txt"})

        self.assertEqual(many.metadata["matches"], 2000)
        self.assertLess(len(many.output), 700)
        self.assertTrue(many.truncated)
        self.assertLess(len(long_line.output), 700)

    async def test_grep_searches_more_than_five_hundred_files(self):
        for number in range(600):
            (self.cwd / f"{number:03}.txt").write_text("hay", encoding="utf-8")
        (self.cwd / "zzz.txt").write_text("needle", encoding="utf-8")

        result = await self.invoke("grep", {"pattern": "needle"})

        self.assertIn("zzz.txt", result.output)

    async def test_grep_says_when_it_did_not_search_every_file(self):
        for number in range(5):
            (self.cwd / f"{number}.txt").write_text("hay", encoding="utf-8")

        with mock.patch.object(GrepTool, "MAX_FILES", 3):
            for pattern in ("needle", "hay"):
                with self.subTest(pattern):
                    result = await self.invoke("grep", {"pattern": pattern})
                    self.assertIn("only the first 3 files were searched", result.output)
                    self.assertTrue(result.truncated)
        with mock.patch.object(GrepTool, "MAX_FILES", 5):
            complete = await self.invoke("grep", {"pattern": "needle"})

        self.assertNotIn("only the first", complete.output)
        self.assertFalse(complete.truncated)

    async def test_grep_does_not_block_other_work(self):
        run = GrepTool._run

        def slow(*args):
            time.sleep(0.5)
            return run(*args)

        with mock.patch.object(GrepTool, "_run", slow):
            search = asyncio.create_task(self.invoke("grep", {"pattern": "x"}))
            await asyncio.sleep(0.05)
            self.assertFalse(search.done(), "nothing else could run meanwhile")
            result = await search
        self.assertTrue(result.success, result.error)

    async def test_grep_does_not_show_the_api_key(self):
        folder = self.cwd / ".ai-agent"
        folder.mkdir()
        (folder / "config.toml").write_text('api_key = "k-123"', encoding="utf-8")
        (self.cwd / "config.toml").write_text("api_key = 1", encoding="utf-8")

        for path in (".", ".ai-agent"):
            result = await self.invoke("grep", {"pattern": "api_key", "path": path})
            self.assertNotIn("k-123", result.output)
        result = await self.invoke("grep", {"pattern": "api_key"})
        self.assertIn("1| api_key = 1", result.output)

    async def test_glob_skips_generated_folders_unless_asked(self):
        for folder in ("src", "node_modules"):
            (self.cwd / folder).mkdir()
            (self.cwd / folder / "a.js").write_text("x", encoding="utf-8")

        everything = await self.invoke("glob", {"pattern": "**/*.js"})
        on_purpose = await self.invoke("glob", {"pattern": "node_modules/*.js"})
        nothing = await self.invoke("glob", {"pattern": "*.zzz"})

        self.assertEqual(everything.output, "src/a.js")
        self.assertEqual(on_purpose.output, "node_modules/a.js")
        self.assertIn("No files found", nothing.output)


class ShellToolTests(AgentTestCase):
    async def test_double_quotes_survive(self):
        result = await self.invoke("shell", {"command": f'{PYTHON} -c "print(40+2)"'})
        self.assertEqual(result.output, "42")

    async def test_secrets_are_hidden(self):
        command = "set" if sys.platform == "win32" else "env"
        result = await self.invoke("shell", {"command": command})
        self.assertNotIn("test-key", result.output)

    async def test_long_output_keeps_the_start_and_the_end(self):
        (self.cwd / "noisy.py").write_text(
            "print('FIRST')\nfor _ in range(5000): print('x' * 80)\nprint('FAILED')",
            encoding="utf-8",
        )
        result = await self.invoke("shell", {"command": f"{PYTHON} noisy.py"})

        self.assertTrue(result.output.startswith("FIRST"))
        self.assertTrue(result.output.endswith("FAILED"))
        self.assertIn("characters left out", result.output)
        self.assertTrue(result.truncated)
        self.assertLess(len(result.output), 31_000)

    async def test_errors_of_a_failed_command_are_sent_once_and_limited(self):
        (self.cwd / "fail.py").write_text(
            "import sys\nsys.stderr.write('e' * 500_000 + '\\nREASON')\nsys.exit(3)",
            encoding="utf-8",
        )
        result = await self.invoke("shell", {"command": f"{PYTHON} fail.py"})
        shown = result.to_model_output()

        self.assertFalse(result.success)
        self.assertEqual(result.error, "Command failed with exit code 3")
        self.assertEqual(shown.count("REASON"), 1)
        self.assertLess(len(shown), 31_000)

    async def test_timeout_stops_the_whole_process_tree(self):
        marker = self.cwd / "marker.txt"
        script = self.cwd / "slow.py"
        script.write_text(
            f"import time; time.sleep(3); open({str(marker)!r}, 'w').close()",
            encoding="utf-8",
        )

        started = time.monotonic()
        result = await self.invoke(
            "shell", {"command": f'{PYTHON} "{script}"', "timeout": 1}
        )
        self.assertIn("timed out", result.error)
        self.assertLess(time.monotonic() - started, 3)

        await asyncio.sleep(3)
        self.assertFalse(marker.exists(), "the command kept running")

    async def test_only_whole_words_are_blocked(self):
        (self.cwd / "halting_problem.py").write_text("print('ok')", encoding="utf-8")
        allowed = await self.invoke(
            "shell", {"command": f"{PYTHON} halting_problem.py"}
        )
        blocked = await self.invoke("shell", {"command": "shutdown"})

        self.assertEqual(allowed.output, "ok")
        self.assertIn("blocked", blocked.error)


class OutputLimitTests(AgentTestCase):
    def test_no_tool_can_flood_the_context(self):
        flood = "START" + "x" * 1_000_000 + "END"
        for result in (
            ToolResult.success_result(flood),
            ToolResult.error_result(flood, output=flood),
        ):
            with self.subTest(result.success):
                shown = result.to_model_output()
                self.assertLess(len(shown), 151_000)
                self.assertIn("START", shown)
                self.assertTrue(shown.endswith("END"))

    def test_the_middle_is_cut_at_line_breaks(self):
        lines = [f"line {number}" for number in range(1000)]
        shortened = truncate_middle("\n".join(lines), 500)
        kept = [line for line in shortened.split("\n") if "left out" not in line]

        self.assertTrue(set(kept) <= set(lines), "a line was cut in half")
        self.assertEqual((kept[0], kept[-1]), ("line 0", "line 999"))

    def test_the_note_counts_what_is_missing(self):
        text = "\n".join(f"line {number}" for number in range(1000))
        start, count, end = re.split(
            r"\n\.\.\. \[([\d,]+) characters left out\] \.\.\.\n",
            truncate_middle(text, 500),
        )
        missing = len(text) - len(start) - len(end)
        self.assertEqual(int(count.replace(",", "")), missing)

    def test_short_text_is_not_changed(self):
        self.assertEqual(truncate_middle("a\nb", 3), "a\nb")

    def test_one_endless_line_still_keeps_both_ends(self):
        shortened = truncate_middle("a" * 1000 + "b" * 1000, 100)
        self.assertTrue(shortened.startswith("a" * 50 + "\n"))
        self.assertTrue(shortened.endswith("\n" + "b" * 50))


class OtherToolTests(AgentTestCase):
    async def test_web_search_respects_max_results(self):
        found = [{"title": "t", "href": "u", "body": "b"}] * 9
        with mock.patch("tools.builtin.web_search.DDGS") as search:
            search.return_value.text.return_value = found
            result = await self.invoke("web_search", {"query": "q", "max_results": 2})

        self.assertEqual(result.metadata["results"], 2)
        self.assertEqual(search.return_value.text.call_args.kwargs["max_results"], 2)

    async def test_action_names_ignore_case(self):
        for tool in ("todos", "memory"):
            with self.subTest(tool):
                self.assertTrue((await self.invoke(tool, {"action": "LIST"})).success)

    def test_nested_parameters_keep_their_definitions(self):
        class Item(BaseModel):
            name: str

        class Params(BaseModel):
            items: list[Item]

        class NestedTool(Tool):
            schema = Params

            async def execute(self, invocation): ...

        parameters = NestedTool(self.config()).to_openai_schema()["parameters"]
        self.assertIn("Item", parameters["$defs"])

    async def test_custom_tools_load_and_a_broken_one_is_reported(self):
        folder = self.cwd / ".ai-agent" / "tools"
        folder.mkdir(parents=True)
        example = Path(".ai-agent/tools/test_tool.py").read_text(encoding="utf-8")
        (folder / "good.py").write_text(example, encoding="utf-8")
        (folder / "bad.py").write_text("raise RuntimeError('oops')", encoding="utf-8")

        with self.assertLogs("tools.discovery", "WARNING") as logs:
            async with Agent(self.config()) as agent:
                self.assertIsNotNone(agent.session.tool_registry.get("test_tool"))

        self.assertIn("oops", logs.output[0])

    def test_prompt_mentions_only_tools_that_exist(self):
        prompt = Path("prompts/system.py").read_text(encoding="utf-8")
        self.assertNotIn("apply_patch", prompt)


class MemoryTests(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.file = self.data / "user_memory.json"

    async def remember(self, key, value):
        params = {"action": "set", "key": key, "value": value}
        return await self.invoke("memory", params)

    async def test_any_character_can_be_saved(self):
        await self.remember("drink", "café ☕")
        self.assertIn("- drink: café ☕", Session(self.config())._load_memory())

    async def test_a_failed_save_keeps_the_old_file(self):
        await self.remember("a", "1")
        before = self.file.read_bytes()

        with mock.patch.object(Path, "write_text", side_effect=OSError("disk full")):
            result = await self.remember("b", "2")

        self.assertFalse(result.success)
        self.assertEqual(self.file.read_bytes(), before)

    async def test_files_written_by_older_versions_are_still_read(self):
        old = '{"entries": {"drink": "café"}}'
        self.file.write_bytes(old.encode("cp1252"))
        with mock.patch("locale.getpreferredencoding", return_value="cp1252"):
            self.assertIn("café", Session(self.config())._load_memory())

    async def test_a_damaged_file_is_kept_aside(self):
        self.file.write_text("{damaged", encoding="utf-8")
        await self.remember("a", "1")

        damaged = self.data / "user_memory.damaged.json"
        self.assertEqual(damaged.read_text(encoding="utf-8"), "{damaged")
        self.assertIn("- a: 1", Session(self.config())._load_memory())


class McpTests(AgentTestCase):
    SERVER = (
        "import os\n"
        "from fastmcp import FastMCP\n"
        "server = FastMCP('demo')\n"
        "@server.tool\n"
        "def add(a: int, b: int) -> int:\n"
        "    'Add two numbers'\n"
        "    return a + b\n"
        "@server.tool\n"
        "def has_key() -> str:\n"
        "    'Can this server see the model key?'\n"
        "    return str('API_KEY' in os.environ)\n"
    )

    async def call(self, session, tool, params):
        return await session.tool_registry.invoke(
            tool, params, self.cwd, session.hook_system, None
        )

    async def test_local_server_and_a_broken_one(self):
        script = self.cwd / "server.py"
        script.write_text(
            self.SERVER + "server.run(show_banner=False)\n", encoding="utf-8"
        )
        servers = {
            "demo": {
                "command": sys.executable,
                "args": [str(script)],
                "startup_timeout_sec": 60,
            },
            "broken": {"command": "no-such-command-anywhere"},
        }

        with self.assertLogs("tools.mcp.mcp_manager", "WARNING") as logs:
            async with Agent(self.config(mcp_servers=servers)) as agent:
                session = agent.session
                result = await self.call(session, "demo__add", {"a": 2, "b": 3})
                has_key = await self.call(session, "demo__has_key", {})
                schema = session.tool_registry.get("demo__add").schema
                self.assertEqual(session.get_stats()["mcp_servers"], 1)

        self.assertEqual(result.output, "5")
        self.assertEqual(has_key.output, "False")
        self.assertEqual(schema["required"], ["a", "b"])
        self.assertIn("broken", logs.output[0])

    def test_transport_is_chosen_from_the_url(self):
        from config.config import MCPServerConfig

        self.assertTrue(MCPServerConfig(url="http://x/sse").uses_sse)
        self.assertFalse(MCPServerConfig(url="http://x/mcp").uses_sse)
        self.assertTrue(MCPServerConfig(url="http://x/a", transport="sse").uses_sse)


class HookTests(AgentTestCase):
    def hooks(self, command, *triggers):
        hooks = [
            {"name": trigger, "trigger": trigger, "command": command}
            for trigger in triggers
        ]
        return self.config(hooks_enabled=True, hooks=hooks)

    async def test_every_trigger_fires_in_order(self):
        import httpx
        import openai

        log = self.data / "log.txt"
        script = self.cwd / "hook.py"
        script.write_text(
            f"import os; f = open({str(log)!r}, 'a')\n"
            "f.write(os.environ['AI_AGENT_TRIGGER'] + ' ')\n",
            encoding="utf-8",
        )
        config = self.hooks(
            f'{PYTHON} "{script}"',
            *("before_agent", "after_agent", "before_tool", "after_tool", "on_error"),
        )
        error = openai.APIError("x", httpx.Request("POST", "http://x"), body=None)
        from tests.helpers import tool_call

        await self.run_agent(
            [[tool_call("list_dir")], [text("Done")], error], "a", "b", config=config
        )

        self.assertEqual(
            log.read_text().split(),
            "before_agent before_tool after_tool after_agent "
            "before_agent on_error after_agent".split(),
        )

    async def test_scripts_run_with_bash(self):
        import shutil

        if sys.platform == "win32" and not shutil.which("bash"):
            self.skipTest("bash is not installed")
        hook = {
            "name": "script",
            "trigger": "before_tool",
            "script": "if [ -n \"$AI_AGENT_TRIGGER\" ]; then\n  echo hi > hooked.txt\nfi\n",
        }
        config = self.config(hooks_enabled=True, hooks=[hook])
        await self.invoke("list_dir", {}, config=config)
        self.assertTrue((self.cwd / "hooked.txt").exists())
