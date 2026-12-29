from pathlib import Path
import tempfile
import unittest

from config.config import Config
from hooks.hook_system import HookSystem
from safety.approval import ApprovalManager
from tools.registry import create_default_registry


def as_in_bash(path, capital=False):
    """C:/x as /c/x"""
    path = Path(path).as_posix()
    letter = path[0].upper() if capital else path[0].lower()
    return f"/{letter}{path[2:]}"


class Check(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.cwd = self.top / "project"
        (self.cwd / "src").mkdir(parents=True)
        (self.cwd / "src" / "a.py").write_text("def find_me():\n    return 1\n", "utf-8")
        (self.top / "outside.txt").write_text("not yours\n", "utf-8")
        self.config = Config(cwd=self.cwd, data_dir=self.top / "data")
        self.registry = create_default_registry(self.config)
        self.questions = []

    async def use(self, name, **params):
        """Every question is answered with no, so nothing outside is ever touched."""

        def refuse(confirmation):
            self.questions.append(confirmation)
            return False

        return await self.registry.invoke(
            name, params, self.cwd, HookSystem(self.config), ApprovalManager(self.config, refuse)
        )

    async def test_reading_tools_find_the_file(self):
        for capital in (False, True):
            file = as_in_bash(self.cwd / "src" / "a.py", capital)
            folder = as_in_bash(self.cwd / "src", capital)
            for name, params, expected in (
                ("read_file", {"path": file}, "find_me"),
                ("code_outline", {"path": file}, "find_me"),
                ("grep", {"pattern": "find_me", "path": folder}, "a.py"),
                ("glob", {"pattern": "*.py", "path": folder}, "a.py"),
                ("list_dir", {"path": folder}, "a.py"),
            ):
                with self.subTest(name, capital=capital):
                    result = await self.use(name, **params)
                    self.assertTrue(result.success, result.error)
                    self.assertIn(expected, result.output)
        self.assertEqual(self.questions, [])

    async def test_writing_tools_change_the_real_file(self):
        file = as_in_bash(self.cwd / "src" / "a.py")
        # Read under one name and changed under the other: it is one file.
        await self.use("read_file", path="src/a.py")
        result = await self.use("edit", path=file, old_string="return 1", new_string="return 2")
        self.assertTrue(result.success, result.error)
        self.assertIn("return 2", (self.cwd / "src" / "a.py").read_text("utf-8"))

        new = as_in_bash(self.cwd / "docs" / "new.txt", capital=True)
        result = await self.use("write_file", path=new, content="hello\n")
        self.assertTrue(result.success, result.error)
        self.assertEqual((self.cwd / "docs" / "new.txt").read_text("utf-8"), "hello\n")
        self.assertEqual(self.questions, [])

    async def test_the_shell_starts_in_the_folder(self):
        for capital in (False, True):
            folder = as_in_bash(self.cwd / "src", capital)
            result = await self.use("shell", command="dir /b", cwd=folder)
            self.assertTrue(result.success, result.error)
            self.assertEqual(result.output.split(), ["a.py"])
        self.assertEqual(self.questions, [])

    async def test_places_outside_need_a_question(self):
        outside = as_in_bash(self.top / "outside.txt")
        drive = as_in_bash(self.cwd)[:2]
        for number, (name, params) in enumerate((
            ("read_file", {"path": outside}),
            ("write_file", {"path": as_in_bash(self.top / "new.txt"), "content": "mine"}),
            ("list_dir", {"path": drive}),
            ("shell", {"command": "dir", "cwd": as_in_bash(self.top)}),
            ("read_file", {"path": as_in_bash(self.cwd) + "/../outside.txt"}),
        ), 1):
            with self.subTest(name, **params):
                result = await self.use(name, **params)
                self.assertFalse(result.success)
                self.assertEqual(len(self.questions), number)
        self.assertFalse((self.top / "new.txt").exists())

    async def test_other_paths_stay(self):
        (self.cwd / "c").mkdir()
        (self.cwd / "c" / "a.py").write_text("in_c = 1\n", "utf-8")
        file = self.cwd / "src" / "a.py"
        for path, expected in (
            *((str(file), "find_me"), (file.as_posix(), "find_me"), ("src/a.py", "find_me")),
            *((r"src\a.py", "find_me"), ("./src/../c/a.py", "in_c"), ("c/a.py", "in_c")),
            (file.as_posix()[2:], "find_me"),  # /x on the drive of the project
        ):
            with self.subTest(path):
                result = await self.use("read_file", path=path)
                self.assertTrue(result.success, result.error)
                self.assertIn(expected, result.output)
        self.assertEqual(self.questions, [])
        self.assertFalse((await self.use("read_file", path="/cache/a.txt")).success)
        self.assertEqual(len(self.questions), 1)


if __name__ == "__main__":
    unittest.main()
