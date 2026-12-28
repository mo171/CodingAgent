import os
from pathlib import Path
import tempfile
import unittest

from fake_api import FakeApi, text, tool_call

NEW_FILE = ("write_file", {"path": "b.txt", "content": "x"})
COMMAND = ("shell", {"command": "echo x> b.txt"})


class Check(unittest.IsolatedAsyncioTestCase):
    async def let_model_ask(self, allowed, name, params):
        """Returns what the model gets back, and the files that exist afterwards."""
        from agent.agent import Agent
        from config.config import Config

        replies = [[tool_call(name, params)], [text("Done")]]
        with (
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
            FakeApi(replies) as api,
        ):
            os.environ["BASE_URL"] = api.url
            project = Path(folder, "project")
            project.mkdir()
            Path(project, "a.txt").write_text("hello", encoding="utf-8")
            config = Config(cwd=project, data_dir=Path(folder, "data"), allowed_tools=allowed)
            async with Agent(config, lambda _: True) as agent:
                async for _ in agent.run("Go"):
                    pass
            files = sorted(file.name for file in project.iterdir())
        messages = api.requests[1]["messages"]
        return "\n".join(m.get("content", "") for m in messages if m["role"] == "tool"), files

    async def test_a_tool_that_is_not_on_the_list_does_not_run(self):
        for name, params in (NEW_FILE, COMMAND):
            with self.subTest(name):
                _, files = await self.let_model_ask(["read_file"], name, params)
                self.assertEqual(files, ["a.txt"])

    async def test_a_tool_on_the_list_runs(self):
        answer, _ = await self.let_model_ask(["read_file"], "read_file", {"path": "a.txt"})
        self.assertIn("hello", answer)
        _, files = await self.let_model_ask(["read_file", "write_file"], *NEW_FILE)
        self.assertEqual(files, ["a.txt", "b.txt"])

    async def test_without_a_list_all_tools_run(self):
        answer, _ = await self.let_model_ask(None, "read_file", {"path": "a.txt"})
        self.assertIn("hello", answer)
        for name, params in (NEW_FILE, COMMAND):
            with self.subTest(name):
                _, files = await self.let_model_ask(None, name, params)
                self.assertEqual(files, ["a.txt", "b.txt"])


if __name__ == "__main__":
    unittest.main()
