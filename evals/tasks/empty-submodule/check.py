import asyncio
from pathlib import Path
import subprocess
import tempfile
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.grep import GrepTool
from utils.files import list_files


class Check(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q")
        (self.root / "main.py").write_text("needle = 1\n", encoding="utf-8")
        (self.root / ".gitmodules").write_text(
            '[submodule "lib"]\n\tpath = lib\n\turl = ../lib\n', encoding="utf-8"
        )
        self.git("add", ".")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},lib")
        (self.root / "lib").mkdir()

    def git(self, *arguments, folder=""):
        subprocess.run(["git", *arguments], cwd=self.root / folder, check=True)

    async def test_an_empty_submodule_does_no_harm(self):
        self.assertEqual(sorted(list_files(self.root)), [".gitmodules", "main.py"])
        grep = GrepTool(Config(cwd=self.root))
        search = ToolInvocation(params={"pattern": "needle"}, cwd=self.root)
        result = await asyncio.wait_for(grep.execute(search), 20)
        self.assertTrue(result.success, result.error)
        self.assertIn("main.py", result.output)

    def test_a_downloaded_submodule_is_still_searched(self):
        self.git("init", "-q", folder="lib")
        (self.root / "lib" / "tool.py").write_text("needle = 2\n", encoding="utf-8")
        self.assertIn("lib/tool.py", list_files(self.root))


unittest.main()
