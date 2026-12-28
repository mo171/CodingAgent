from pathlib import Path
import tempfile
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.edit_file import EditTool
from tools.builtin.write_file import WriteFileTool


class Check(unittest.IsolatedAsyncioTestCase):
    async def change(self, tool, before, **params):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "a.txt")
            file.write_bytes(before)
            result = await tool(Config(cwd=folder)).execute(
                ToolInvocation(params={"path": "a.txt", **params}, cwd=Path(folder))
            )
            self.assertTrue(result.success, result.error)
            return file.read_bytes()

    async def edit(self, end):
        before = end.join([b"one", b"two", b"three", "café".encode(), b""])
        after = await self.change(
            EditTool, before, old_string="two\nthree", new_string="2\n2b\n3"
        )
        self.assertEqual(after, end.join([b"one", b"2", b"2b", b"3", "café".encode(), b""]))

    async def overwrite(self, end):
        before = end.join([b"one", b"two", b""])
        after = await self.change(WriteFileTool, before, content="1\n2\n3\n")
        self.assertEqual(after, end.join([b"1", b"2", b"3", b""]))

    async def test_an_edit_keeps_unix_endings(self):
        await self.edit(b"\n")

    async def test_an_edit_keeps_windows_endings(self):
        await self.edit(b"\r\n")

    async def test_overwriting_keeps_unix_endings(self):
        await self.overwrite(b"\n")

    async def test_overwriting_keeps_windows_endings(self):
        await self.overwrite(b"\r\n")


if __name__ == "__main__":
    unittest.main()
