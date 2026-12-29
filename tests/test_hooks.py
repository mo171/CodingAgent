import asyncio
import sys
from unittest import mock

from agent.agent import Agent
from config.config import HookConfig
from tests.helpers import AgentTestCase, FakeModel, text, tool_call
from tools.base import ToolResult
from tools.builtin.list_dir import ListDirTool
from tools.builtin.read_file import ReadFileTool
from tools.builtin.write_file import WriteFileTool


class HookTests(AgentTestCase):
    def hook(self, trigger, code, **settings) -> HookConfig:
        file = self.cwd / f"{trigger}.py"
        file.write_text(code, encoding="utf-8")
        command = f'"{sys.executable}" {file.name}'
        return HookConfig(name="h", trigger=trigger, command=command, **settings)

    async def use(self, *hooks, name="write_file", **params):
        params = params or {"path": "a.txt", "content": "x"}
        config = self.config(hooks_enabled=True, hooks=list(hooks))
        return await self.invoke(name, params, config=config)

    async def test_the_model_learns_why_it_was_blocked(self):
        hook = self.hook("before_tool", "import sys; print('not on Fridays'); sys.exit(2)")
        result = await self.use(hook)
        self.assertFalse((self.cwd / "a.txt").exists())
        self.assertIn("not on Fridays", result.error)

    async def test_nobody_is_asked_about_a_blocked_call(self):
        hook = self.hook("before_tool", "import sys; sys.exit(2)")
        config = self.config(hooks_enabled=True, hooks=[hook])
        await self.invoke("shell", {"command": "python x"}, config=config, answer=True)
        self.assertEqual(self.questions, [])

    async def test_a_hook_that_does_not_work_is_reported_and_blocks_nothing(self):
        cases = (
            ("exit code 1", "import sys; sys.exit(1)", 60),
            ("no end after", "import time; time.sleep(9)", 2),
        )
        for problem, code, seconds in cases:
            with self.subTest(problem), self.assertLogs("hooks", "WARNING") as logs:
                hook = self.hook("before_tool", code, timeout_sec=seconds)
                result = await self.use(hook, name="list_dir", path=".")
                self.assertTrue(result.success)
                self.assertIn(problem, logs.output[0])

    async def test_what_a_hook_finds_reaches_the_model(self):
        bad = self.hook("after_tool", "import sys; print('line too long'); sys.exit(1)")
        result = await self.use(bad)
        self.assertTrue(result.success)
        self.assertIn("line too long", result.to_model_output())

        good = self.hook("after_tool", "print('all fine')")
        self.assertEqual((await self.use(good, path="b.txt", content="x")).notes, [])

    async def test_a_hook_can_be_for_some_tools_only(self):
        hook = self.hook("before_tool", "import sys; sys.exit(2)", tools=["shell"])
        self.assertTrue((await self.use(hook)).success)
        self.assertFalse((await self.use(hook, name="shell", command="echo")).success)


class TogetherTests(AgentTestCase):
    async def test_results_stay_in_order_and_edits_wait(self):
        (self.cwd / "a.txt").write_text("old", encoding="utf-8")
        change = {"path": "a.txt", "old_string": "old", "new_string": "new"}
        calls = [
            tool_call("read_file", {"path": "a.txt"}, id="1", index=0),
            tool_call("list_dir", {}, id="2", index=1),
            # Only possible after the first has finished
            tool_call("edit", change, id="3", index=2),
            tool_call("read_file", {"path": "a.txt"}, id="4", index=3),
        ]
        events, _, messages = await self.run_agent([calls, [text("Done")]])
        results = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertIn("old", results[0])
        self.assertEqual(results[1], "a.txt")
        self.assertIn("replaced 1", results[2])
        self.assertIn("new", results[3])
        done = [e.data["call_id"] for e in events if e.type == "tool_call_complete"]
        self.assertEqual(done, ["1", "2", "3", "4"])

    async def test_nothing_overlaps_with_a_change(self):
        (self.cwd / "a.txt").write_text("old", encoding="utf-8")
        running, overlaps = [], []

        def slow(name):
            async def execute(*_):
                running.append(name)
                overlaps.append(set(running))
                for _ in range(20):
                    await asyncio.sleep(0)
                running.remove(name)
                return ToolResult.success_result(name)

            return execute

        write = {"path": "b.txt", "content": "x"}
        names = ["read_file", "list_dir", "write_file", "write_file", "read_file"]
        parameters = [{"path": "a.txt"}, {}, write, write, {"path": "a.txt"}]
        calls = [
            tool_call(name, params, id=str(index), index=index)
            for index, (name, params) in enumerate(zip(names, parameters))
        ]
        with (
            mock.patch.object(ReadFileTool, "execute", slow("read")),
            mock.patch.object(ListDirTool, "execute", slow("list")),
            mock.patch.object(WriteFileTool, "execute", slow("write")),
        ):
            await self.run_agent([calls, [text("Done")]])
        self.assertIn({"read", "list"}, overlaps)
        self.assertEqual([seen for seen in overlaps if "write" in seen], [{"write"}] * 2)
        self.assertEqual(len(overlaps), 5)

    async def test_ctrl_c_keeps_what_the_others_have_read(self):
        (self.cwd / "a.txt").write_text("CONTENT", encoding="utf-8")
        calls = [
            tool_call("list_dir", {}, id="1", index=0),
            tool_call("read_file", {"path": "a.txt"}, id="2", index=1),
        ]
        async with Agent(self.config()) as agent:
            agent.session.client._client = FakeModel([calls, [text("Done")]])
            with mock.patch.object(
                ListDirTool, "execute", side_effect=asyncio.CancelledError
            ):
                with self.assertRaises(asyncio.CancelledError):
                    async for _ in agent.run("go"):
                        pass
            messages = agent.session.conversation.messages()
        interrupted, read = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertIn("interrupted", interrupted)
        self.assertIn("CONTENT", read)
