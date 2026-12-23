from pathlib import Path
import tempfile
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.read_file import ReadFileTool
from utils.text import count_tokens


class Check(unittest.IsolatedAsyncioTestCase):
    async def read(self, **params):
        with tempfile.TemporaryDirectory() as folder:
            lines = [f"value_{n} = compute(alpha, beta, {n})" for n in range(1, 6001)]
            Path(folder, "large.py").write_text("\n".join(lines), encoding="utf-8")
            tool = ReadFileTool(Config(cwd=folder))
            return await tool.execute(
                ToolInvocation(params={"path": "large.py", **params}, cwd=Path(folder))
            )

    async def test_a_large_file_is_shown_in_part(self):
        result = await self.read()
        self.assertTrue(result.success, result.error)
        self.assertIn("value_1 = ", result.output)
        self.assertIn("value_500 = ", result.output)
        self.assertTrue(result.truncated)
        self.assertLess(count_tokens(result.output), 27_000)

    async def test_a_part_of_it_can_be_read(self):
        result = await self.read(offset=5000, limit=3)
        self.assertTrue(result.success, result.error)
        self.assertIn("value_5000 = ", result.output)
        self.assertNotIn("value_5003 = ", result.output)


unittest.main()
