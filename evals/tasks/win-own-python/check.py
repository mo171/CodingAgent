import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.shell import ShellTool
from workspace.workspace import Workspace

SHOW = "import sys; print(sys.prefix)"


class Check(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.top = Path(folder.name).resolve()
        cls.environment = cls.top / "own env"
        make = [sys.executable, "-m", "venv", "--without-pip", str(cls.environment)]
        subprocess.run(make, check=True, timeout=90)
        # What another Python of the computer would be: found by its name alone.
        cls.others = cls.top / "others"
        cls.others.mkdir()
        for name in ("python", "python3"):
            text = f"#!/bin/sh\necho another {name}\n"
            (cls.others / name).write_text(text, encoding="utf-8", newline="\n")
        shutil.copy(sys.executable, cls.others / "python.exe")

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name).resolve()

    async def run_shell(self, command, *first):
        """With these folders at the start of the PATH."""
        path = os.pathsep.join([*map(str, first), os.environ["PATH"]])
        config = Config(cwd=self.cwd)
        with mock.patch.dict(os.environ, {"PATH": path}):
            return await ShellTool(config).execute(
                ToolInvocation(
                    params={"command": command}, cwd=self.cwd, workspace=Workspace(config)
                )
            )

    async def assert_prefix(self, command, environment):
        result = await self.run_shell(command, environment / "Scripts", self.others)
        self.assertTrue(result.success, f"{command}\n{result.output}")
        found = Path(result.output.strip())
        self.assertEqual(str(found).lower(), str(environment).lower(), command)

    async def test_python3_is_the_one_of_the_environment(self):
        await self.assert_prefix(f"python3 -c '{SHOW}'", self.environment)
        await self.assert_prefix(f"cd / && python3 -c '{SHOW}' | cat", self.environment)

    async def test_arguments_input_and_exit_code_arrive(self):
        (self.cwd / "a.py").write_text(
            "import sys\nprint(sys.argv[1:], sys.stdin.read().split())\nsys.exit(5)\n"
        )
        result = await self.run_shell(
            "echo one two | python3 a.py 'a  b' \"\" '*' 'c\"d'",
            *(self.environment / "Scripts", self.others),
        )
        self.assertIn("""['a  b', '', '*', 'c"d'] ['one', 'two']""", result.output)
        self.assertEqual(result.exit_code, 5)

    async def test_programs_that_a_command_starts_find_it_too(self):
        script = f"#!/bin/bash\npython3 -c '{SHOW}'\n"
        (self.cwd / "run.sh").write_text(script, encoding="utf-8", newline="\n")
        await self.assert_prefix("bash run.sh", self.environment)
        (self.cwd / "show.py").write_text(SHOW)
        await self.assert_prefix("echo show.py | xargs -I% bash -c 'python3 %'", self.environment)

    async def test_a_python3_of_the_environment_is_used(self):
        environment = self.top / "with3"
        if not environment.exists():
            shutil.copytree(self.environment, environment)
            scripts = environment / "Scripts"
            shutil.copy(scripts / "python.exe", scripts / "python3.exe")
        result = await self.run_shell("command -v python3", environment / "Scripts", self.others)
        self.assertIn("with3/Scripts/python3", result.output.replace("\\", "/"))
        await self.assert_prefix(f"python3 -c '{SHOW}'", environment)

    async def test_without_an_environment_it_stays(self):
        for command in ("python3 -V", "bash -c 'python3 -V'"):
            # The environment is there, but it is not the first.
            result = await self.run_shell(command, self.others, self.environment / "Scripts")
            self.assertEqual(result.output.strip(), "another python3", command)

    async def test_nothing_else_changes(self):
        places = (self.environment / "Scripts", self.others)
        result = await self.run_shell("echo hi; echo python3 \"python3\"", *places)
        self.assertEqual(result.output.split(), ["hi", "python3", "python3"])
        self.assertEqual(result.notes, [])
        result = await self.run_shell("python3 -c 'print(1)' && exit 4", *places)
        self.assertEqual((result.output.split()[0], result.exit_code), ("1", 4))
        self.assertEqual(result.notes, [])
        self.assertEqual(os.listdir(self.cwd), [])
        result = await self.run_shell(f"python -c '{SHOW}'", *places)
        self.assertEqual(result.output.strip().lower(), str(self.environment).lower())


if __name__ == "__main__":
    unittest.main()
