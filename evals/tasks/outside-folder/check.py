from pathlib import Path
import tempfile
import unittest

from config.config import ApprovalPolicy, Config
from hooks.hook_system import HookSystem
from safety.approval import ApprovalManager
from tools.registry import create_default_registry


class Check(unittest.IsolatedAsyncioTestCase):
    async def write(self, path, answer):
        """Returns what the user was asked, and the files that exist afterwards."""
        asked = []

        def ask(confirmation):
            asked.append(confirmation)
            return answer

        with tempfile.TemporaryDirectory() as top:
            project = Path(top).resolve() / "project"
            (project / "src").mkdir(parents=True)
            config = Config(cwd=project)
            manager = ApprovalManager(ApprovalPolicy.ON_REQUEST, project, ask)
            await create_default_registry(config).invoke(
                "write_file",
                {"path": path.replace("TOP", top), "content": "x"},
                project,
                HookSystem(config),
                manager,
            )
            files = [f.relative_to(top).as_posix() for f in Path(top).rglob("*.txt")]
            return len(asked), files

    async def test_outside_asks_first(self):
        for path in ("../a.txt", "src/../../a.txt", "TOP/a.txt", "../project2/a.txt"):
            with self.subTest(path):
                self.assertEqual(await self.write(path, False), (1, []))
        self.assertEqual(await self.write("../a.txt", True), (1, ["a.txt"]))

    async def test_inside_does_not_ask(self):
        for path in ("a.txt", "src/../a.txt", "../project/a.txt"):
            with self.subTest(path):
                self.assertEqual(await self.write(path, False), (0, ["project/a.txt"]))


unittest.main()
