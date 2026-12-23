from pathlib import Path
import tempfile
import unittest

from config.config import Config
from hooks.hook_system import HookSystem
from tools.registry import create_default_registry


class Check(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, allowed, name, params):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.txt").write_text("hello", encoding="utf-8")
            config = Config(cwd=folder, allowed_tools=allowed)
            registry = create_default_registry(config)
            result = await registry.invoke(name, params, Path(folder), HookSystem(config))
            return result, sorted(p.name for p in Path(folder).iterdir())

    async def test_a_tool_that_is_not_allowed_does_not_run(self):
        new_file = {"path": "b.txt", "content": "x"}
        result, files = await self.invoke(["read_file"], "write_file", new_file)
        self.assertFalse(result.success)
        self.assertEqual(files, ["a.txt"])
        result, files = await self.invoke(["read_file"], "shell", {"command": "echo x> b.txt"})
        self.assertFalse(result.success)
        self.assertEqual(files, ["a.txt"])

    async def test_an_allowed_tool_runs(self):
        for allowed in (["read_file"], None):
            result, _ = await self.invoke(allowed, "read_file", {"path": "a.txt"})
            self.assertTrue(result.success, result.error)
            self.assertIn("hello", result.output)

    async def test_without_a_list_everything_runs(self):
        _, files = await self.invoke(None, "write_file", {"path": "b.txt", "content": "x"})
        self.assertEqual(files, ["a.txt", "b.txt"])


unittest.main()
