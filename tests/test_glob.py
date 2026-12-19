import shutil
from unittest import mock

from tests.test_files import FileTestCase


class GlobToolTests(FileTestCase):
    async def glob(self, pattern: str, **options) -> str:
        self.result = await self.invoke("glob", {"pattern": pattern, **options})
        return self.result.to_model_output()

    async def test_finds_names_in_any_folder(self):
        for path in ("src/deep/todo.py", "todo.py", "todo.txt"):
            self.write(path)
        self.assertEqual(await self.glob("todo.py"), "src/deep/todo.py\ntodo.py")
        self.assertEqual(await self.glob("**/todo.py"), "src/deep/todo.py\ntodo.py")
        self.assertEqual(await self.glob("*.py", path="src"), "src/deep/todo.py")

    async def test_ignored_files_only_when_asked(self):
        self.git("init", "-q")
        self.write(".gitignore", "out/\n")
        self.write("out/a.js")
        self.write("src/a.js")
        self.assertEqual(await self.glob("*.js"), "src/a.js")
        self.assertEqual(await self.glob("out/*.js"), "out/a.js")

    async def test_code_comes_before_built_files(self):
        for path in ("dist/app.js", "tests/app.js", "web/app.js"):
            self.write(path)
        with mock.patch.object(shutil, "which", return_value=None):
            output = await self.glob("app.js")
        self.assertEqual(output, "web/app.js\ntests/app.js\ndist/app.js")

    async def test_many_files_are_counted_by_folder(self):
        for number in range(150):
            self.write(f"part{number % 3}/{number:03}.py")
        output = await self.glob("*.py")
        self.assertTrue(self.result.truncated)
        self.assertEqual(self.result.metadata["matches"], 150)
        self.assertEqual(output.count(".py\n"), 100)
        self.assertIn("50 more files in: part2/ (50 files)", output)

    async def test_a_name_that_is_almost_right(self):
        self.write("src/UserCard.jsx")
        output = await self.glob("usercard.jsx")
        self.assertIn("src/UserCard.jsx", output)
        self.assertIn("ignoring case", output)


class FolderOutlineTests(FileTestCase):
    async def outline(self, path: str = ".") -> str:
        return (await self.invoke("code_outline", {"path": path})).to_model_output()

    async def test_a_project_without_code_lists_its_files(self):
        self.write("README.md")
        self.write("k8s/db.yml")
        self.write("k8s/data.csv")
        self.write("db.env", "PASSWORD=hunter2\n")
        output = await self.outline()
        self.assertIn("README.md", output)
        self.assertIn("k8s/db.yml", output)
        self.assertNotIn("hunter2", output)
        self.assertNotIn("data.csv", output)

    async def test_the_readme_and_settings_are_named_next_to_code(self):
        self.write("README.md")
        self.write("package.json", "{}")
        self.write("docs/deep/notes.md")
        for name in "abc":
            self.write(f"src/{name}.js", "function run() {}\n")
        output = await self.outline()
        self.assertIn("src/a.js: run", output)
        self.assertIn("Other files: README.md, package.json", output)
        self.assertNotIn("notes.md", output)

    async def test_the_most_used_files_stay_when_it_gets_long(self):
        self.write("zz/core.py", "def central_helper(): pass\n")
        for number in range(300):
            self.write(
                f"pages/page_number_{number:03}.py",
                f"def page{number}():\n    central_helper()\n",
            )
        output = await self.outline()
        self.assertIn("Most used: zz/core.py (central_helper)", output)
        self.assertLess(len(output), 5_000)
