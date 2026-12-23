from pathlib import Path
import tempfile
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.grep import GrepTool

SECRET = "hunter2"
LINES = f"DB_PASSWORD={SECRET}a\nDEBUG=1\nMAIL_PASSWORD={SECRET}b\n"


class Check(unittest.IsolatedAsyncioTestCase):
    async def grep(self, names, path="."):
        with tempfile.TemporaryDirectory() as folder:
            for name in names:
                file = Path(folder, name)
                file.parent.mkdir(exist_ok=True)
                file.write_text(LINES, encoding="utf-8")
            result = await GrepTool(Config(cwd=folder)).execute(
                ToolInvocation(
                    params={"pattern": "PASSWORD", "path": path}, cwd=Path(folder)
                )
            )
            self.assertTrue(result.success, result.error)
            return result.to_model_output()

    async def test_secrets_are_counted_but_not_shown(self):
        for name in (".env", ".env.local", ".env.production", "deploy/prod.env"):
            with self.subTest(name):
                shown = await self.grep([name], name)
                self.assertNotIn(SECRET, shown)
                self.assertIn(Path(name).name, shown)
                self.assertRegex(shown, r"\b2\b")

    async def test_when_a_folder_is_searched(self):
        shown = await self.grep(["deploy/prod.env", "app.py"])
        self.assertEqual(shown.count(SECRET), 2)  # the two lines of app.py
        self.assertIn("app.py", shown)
        self.assertIn("prod.env", shown)

    async def test_an_example_is_shown(self):
        for name in (".env.example", "settings.py", "environment.py"):
            with self.subTest(name):
                self.assertEqual((await self.grep([name], name)).count(SECRET), 2)


unittest.main()
