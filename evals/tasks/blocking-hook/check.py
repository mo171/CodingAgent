from pathlib import Path
import tempfile
import unittest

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

    async def test_exit_code_2_blocks_and_says_why(self):
        script = "import sys; print('no writes on Friday', file=sys.stderr); sys.exit(2)"
        result, written = await self.write(script)
        self.assertFalse(written)
        self.assertFalse(result.success)
        self.assertIn("no writes on Friday", result.to_model_output())

    async def test_any_of_several_hooks_can_block(self):
        result, written = await self.write("print('fine')", "import sys; sys.exit(2)")
        self.assertFalse(written)
        self.assertFalse(result.success)

    async def test_other_exit_codes_do_not_block(self):
        for script in ("print('fine')", "import sys; sys.exit(1)"):
            result, written = await self.write(script)
            self.assertTrue(written)
            self.assertTrue(result.success, result.error)

    async def test_a_hook_after_the_tool_cannot_undo_it(self):
        result, written = await self.write("import sys; sys.exit(2)", trigger="after_tool")
        self.assertTrue(written)
        self.assertTrue(result.success, result.error)


unittest.main()
