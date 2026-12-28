from pathlib import Path
import subprocess
import tempfile
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.glob import GlobTool
from tools.builtin.grep import GrepTool

GIT = ["git", "-c", "user.name=a", "-c", "user.email=a@example.com"]
GIT += ["-c", "commit.gpgsign=false", "-c", "protocol.file.allow=always"]


class Check(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        library = Path(folder.name, "library")
        self.project = Path(folder.name, "project")
        for place, name in ((library, "tool.py"), (self.project, "main.py")):
            place.mkdir()
            place.joinpath(name).write_text("needle = 1\n", encoding="utf-8")
            self.git(place, "init", "-q")
        self.git(library, "add", ".")
        self.git(library, "commit", "-q", "-m", "Start")
        self.git(self.project, "submodule", "--quiet", "add", library.as_posix(), "lib")
        self.git(self.project, "add", ".")
        self.git(self.project, "commit", "-q", "-m", "Start")

    def git(self, place, *arguments):
        subprocess.run([*GIT, *arguments], cwd=place, check=True, capture_output=True)

    def empty_the_submodule(self):
        """As after a clone without --recurse-submodules."""
        self.git(self.project, "submodule", "deinit", "-q", "-f", "lib")
        self.assertEqual(list(self.project.joinpath("lib").iterdir()), [])

    async def use(self, tool, pattern):
        result = await tool(Config(cwd=self.project)).execute(
            ToolInvocation(params={"pattern": pattern}, cwd=self.project)
        )
        self.assertTrue(result.success, result.error)
        return result.to_model_output().replace("\\", "/")

    async def test_grep_works_with_an_empty_submodule(self):
        self.empty_the_submodule()
        self.assertIn("main.py", await self.use(GrepTool, "needle"))

    async def test_glob_works_with_an_empty_submodule(self):
        self.empty_the_submodule()
        self.assertIn("main.py", await self.use(GlobTool, "*.py"))

    async def test_a_downloaded_submodule_is_still_searched(self):
        for tool, pattern in ((GrepTool, "needle"), (GlobTool, "*.py")):
            found = await self.use(tool, pattern)
            self.assertIn("main.py", found)
            self.assertIn("lib/tool.py", found)


if __name__ == "__main__":
    unittest.main()
