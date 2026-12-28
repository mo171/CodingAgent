import os
from pathlib import Path
import tempfile
import unittest

from agent.agent import Agent
from fake_api import FakeApi, text, tool_call

from config.config import Config
from hooks.hook_system import HookSystem
from tools.registry import create_default_registry


class Check(unittest.IsolatedAsyncioTestCase):
    async def write(self, *hooks, trigger="before_tool"):
        """Runs write_file with these hook scripts. Returns the result and whether the
        file was written."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            settings = []
            for number, script in enumerate(hooks):
                Path(folder, f"hook{number}.py").write_text(script, encoding="utf-8")
                command = f"python hook{number}.py"
                settings.append({"name": f"h{number}", "trigger": trigger, "command": command})
            config = Config(cwd=folder, hooks_enabled=True, hooks=settings)
            result = await create_default_registry(config).invoke(
                "write_file",
                {"path": "new.txt", "content": "x"},
                Path(folder),
                HookSystem(config),
            )
            return result, Path(folder, "new.txt").exists()

    async def test_exit_code_2_stops_the_tool(self):
        result, written = await self.write("import sys; sys.exit(2)")
        self.assertFalse(written)
        self.assertFalse(result.success)

    async def test_the_reason_can_come_from_stderr(self):
        result, _ = await self.write(
            "import sys; print('no writes on Friday', file=sys.stderr); sys.exit(2)"
        )
        self.assertIn("no writes on Friday", result.to_model_output())

    async def test_the_reason_can_come_from_stdout(self):
        result, _ = await self.write("import sys; print('no writes on Friday'); sys.exit(2)")
        self.assertIn("no writes on Friday", result.to_model_output())

    async def test_one_of_several_hooks_is_enough(self):
        fine, stop = "print('fine')", "import sys; print('not this one'); sys.exit(2)"
        for hooks in ((fine, stop), (stop, fine)):
            result, written = await self.write(*hooks)
            self.assertFalse(written)
            self.assertFalse(result.success)
            self.assertIn("not this one", result.to_model_output())

    async def test_other_exit_codes_let_the_tool_run(self):
        for code in (0, 1, 3):
            with self.subTest(code):
                result, written = await self.write(f"import sys; sys.exit({code})")
                self.assertTrue(written)
                self.assertTrue(result.success, result.error)

    async def test_a_hook_after_the_tool_blocks_nothing(self):
        result, written = await self.write("import sys; sys.exit(2)", trigger="after_tool")
        self.assertTrue(written)
        self.assertTrue(result.success, result.error)

    async def test_a_hook_before_the_agent_blocks_nothing(self):
        replies = [[tool_call("write_file", {"path": "new.txt", "content": "x"})], [text("Done")]]
        with (
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
            FakeApi(replies) as api,
        ):
            os.environ["BASE_URL"] = api.url
            Path(folder, "hook.py").write_text("import sys; sys.exit(2)", encoding="utf-8")
            hook = {"name": "h", "trigger": "before_agent", "command": "python hook.py"}
            config = Config(
                cwd=folder, data_dir=Path(folder, "data"), hooks_enabled=True, hooks=[hook]
            )
            async with Agent(config, lambda _: True) as agent:
                async for _ in agent.run("Go"):
                    pass
            self.assertTrue(Path(folder, "new.txt").exists())


if __name__ == "__main__":
    unittest.main()
