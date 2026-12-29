import asyncio
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time
import unittest

from config.config import Config, HookConfig, HookTrigger
from hooks.hook_system import HookSystem
from tools.base import ToolInvocation
from tools.builtin.shell import ShellTool
from workspace.checks import find_checks
from workspace.workspace import Workspace

PYTHON = f"'{Path(sys.executable).as_posix()}'"


def make_environment(folder):
    make = [sys.executable, "-m", "venv", "--without-pip", str(folder)]
    subprocess.run(make, check=True, timeout=60)


class Check(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name).resolve()
        self.config = Config(cwd=self.cwd)
        self.addCleanup(self.remove_nul)

    def remove_nul(self):
        """Windows deletes a file with this name only if it is asked in this way."""
        if "nul" in map(str.lower, os.listdir(self.cwd)):
            os.unlink(f"\\\\?\\{self.cwd}\\nul")

    async def run_shell(self, command, **params):
        return await ShellTool(self.config).execute(
            ToolInvocation(
                params={"command": command, **params},
                cwd=self.cwd,
                workspace=Workspace(self.config),
            )
        )

    async def assert_prints(self, command, expected):
        result = await self.run_shell(command)
        self.assertTrue(result.success, f"{command}\n{result.error}\n{result.output}")
        self.assertEqual(result.output.replace("\r\n", "\n"), expected, command)

    async def test_quotes_and_backslashes_arrive(self):
        await self.assert_prints("echo 'a b' \"c  d\" e\\ f", "a b c  d e f")
        choose = random.Random(3)
        letters = list("ab \"'\\\\\\$`*?[]{}()<>|&;!#~%^=\té€")
        for _ in range(12):
            text = "".join(choose.choice(letters) for _ in range(40)) + "."
            quoted = text.replace("'", "'\\''")
            await self.assert_prints(f"printf %s '<{quoted}'", f"<{text}")

    async def test_all_lines_of_a_script_run(self):
        script = "\nimport sys\nprint('ran')\nsys.exit(3)\n"
        result = await self.run_shell(f'{PYTHON} -c "{script}"')
        self.assertFalse(result.success)
        self.assertEqual(result.exit_code, 3)
        self.assertIn("ran", result.output)
        await self.assert_prints("for n in 1 2; do\n  echo $n\ndone\necho end", "1\n2\nend")

    async def test_a_command_has_no_input(self):
        read = f'{PYTHON} -c "import sys; print(len(sys.stdin.read()))"'
        result = await self.run_shell(f"{read} && echo more", timeout=30)
        self.assertEqual(result.output.split(), ["0", "more"])

    async def test_nul_does_not_become_a_file(self):
        for command in ("ls missing 2>nul; echo a", "echo a >NUL 2>&1 && echo a", "echo a 2> nul"):
            result = await self.run_shell(command)
            self.assertEqual(result.output.strip(), "a", command)
        self.assertNotIn("nul", [name.lower() for name in os.listdir(self.cwd)])
        await self.assert_prints("echo 'a >nul'", "a >nul")

    def test_the_model_is_told(self):
        description = ShellTool(self.config).description.lower()
        self.assertIn("bash", description)
        self.assertNotIn("cmd.exe", description)

    async def test_proposed_checks_can_be_run(self):
        make_environment(self.cwd / ".venv")
        (self.cwd / "test_it.py").write_text(
            "import sys, unittest\nclass T(unittest.TestCase):\n"
            "    def test_it(self): self.assertIn('.venv', sys.prefix)\n"
        )
        checks = find_checks(self.cwd)
        self.assertEqual(len(checks), 1, checks)
        result = await self.run_shell(checks[0])
        self.assertTrue(result.success, f"{checks[0]}\n{result.output}")

    async def test_the_script_of_a_hook_runs(self):
        script = "if [[ 1 -lt 2 ]]; then\n  echo 'it ran \\n' > hook.txt\nfi\n"
        hook = HookConfig(name="note", trigger=HookTrigger.BEFORE_AGENT, script=script)
        self.config.hooks, self.config.hooks_enabled = [hook], True
        await HookSystem(self.config).trigger_before_agent("hi")
        self.assertEqual((self.cwd / "hook.txt").read_text().strip(), "it ran \\n")

    async def test_results_are_reported_as_before(self):
        (self.cwd / "sub").mkdir()
        (self.cwd / "sub" / "a.txt").write_text("x")
        result = await self.run_shell("ls", cwd="sub")
        self.assertEqual((result.success, result.output.strip()), (True, "a.txt"))
        result = await self.run_shell(f'{PYTHON} -c "import sys; print(1); sys.exit(7)"')
        self.assertEqual((result.success, result.exit_code), (False, 7))
        result = await self.run_shell("echo x > new.txt")
        self.assertTrue(any("new.txt" in note for note in result.notes), result.notes)

    async def test_a_timeout_still_stops_the_command(self):
        (self.cwd / "slow.py").write_text(
            "import time\nprint('begun', flush=True)\ntime.sleep(14)\nopen('late.txt', 'w').close()"
        )
        started = time.monotonic()
        result = await self.run_shell(f"{PYTHON} slow.py", timeout=5)
        self.assertLess(time.monotonic() - started, 12)
        self.assertFalse(result.success)
        self.assertIn("begun", result.output)
        await asyncio.sleep(max(0, started + 17 - time.monotonic()))
        self.assertFalse((self.cwd / "late.txt").exists())


if __name__ == "__main__":
    unittest.main()
