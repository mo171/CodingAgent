from pathlib import Path
import tempfile
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.grep import GrepTool

SECRET = "hunter2"
LINES = f"DB_PASSWORD={SECRET}a\nDEBUG=1\nMAIL_PASSWORD={SECRET}b\n"


class Check(unittest.IsolatedAsyncioTestCase):
    async def grep(self, files, path="."):
        with tempfile.TemporaryDirectory() as folder:
            for name, lines in files.items():
                file = Path(folder, name)
                file.parent.mkdir(exist_ok=True)
                file.write_text(lines, encoding="utf-8")
            result = await GrepTool(Config(cwd=folder)).execute(
                ToolInvocation(
                    params={"pattern": "PASSWORD", "path": path}, cwd=Path(folder)
                )
            )
            self.assertTrue(result.success, result.error)
            return result.to_model_output()

    async def test_a_secret_file_is_named_and_counted_but_not_shown(self):
        for name in (".env", ".env.local", ".env.production", "deploy/prod.env"):
            with self.subTest(name):
                shown = await self.grep({name: LINES}, name)
                self.assertNotIn(SECRET, shown)
                self.assertIn(Path(name).name, shown)
                self.assertRegex(shown, r"\b2\b")

    async def test_the_same_when_a_folder_is_searched(self):
        # Three lines in one file, two in the other: the number belongs to its file.
        secret = LINES + f"ADMIN_PASSWORD={SECRET}c\n"
        shown = await self.grep({"deploy/prod.env": secret, "app.py": LINES})
        self.assertEqual(shown.count(SECRET), 2)  # the two lines of app.py
        self.assertIn("app.py", shown)
        self.assertIn("prod.env", shown)
        self.assertRegex(shown, r"\b3\b")

    async def test_an_example_file_is_shown(self):
        shown = await self.grep({".env.example": LINES}, ".env.example")
        self.assertEqual(shown.count(SECRET), 2)

    async def test_other_files_are_shown(self):
        for name in ("settings.py", "environment.py"):
            with self.subTest(name):
                self.assertEqual((await self.grep({name: LINES}, name)).count(SECRET), 2)


if __name__ == "__main__":
    unittest.main()
