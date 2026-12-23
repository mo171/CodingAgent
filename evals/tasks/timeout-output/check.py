from pathlib import Path
import tempfile
import time
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.shell import ShellTool

SLOW = """
import sys, time
print("FAILED test_login", flush=True)
print("warning: old key", file=sys.stderr, flush=True)
time.sleep(12)
open("still_running.txt", "w").close()
"""


class Check(unittest.IsolatedAsyncioTestCase):
    async def run_script(self, script, wait=0.0, **params):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            Path(folder, "script.py").write_text(script, encoding="utf-8")
            started = time.monotonic()
            result = await ShellTool(Config(cwd=folder)).execute(
                ToolInvocation(
                    params={"command": "python script.py", **params}, cwd=Path(folder)
                )
            )
            seconds = time.monotonic() - started
            time.sleep(wait)
            return result, seconds, Path(folder, "still_running.txt").exists()

    async def test_what_was_printed_is_kept(self):
        result, seconds, went_on = await self.run_script(SLOW, wait=9, timeout=5)
        shown = result.to_model_output()
        self.assertFalse(result.success)
        self.assertIn("FAILED test_login", shown)
        self.assertIn("warning: old key", shown)
        self.assertIn("timed out", shown.lower())
        self.assertLess(seconds, 11)
        self.assertFalse(went_on, "the command was not stopped")

    async def test_other_commands_work_as_before(self):
        result, _, _ = await self.run_script("print('x' * 200_000); print('the end')")
        self.assertTrue(result.success, result.error)
        self.assertIn("the end", result.output)
        script = "import sys; print('out'); print('bad', file=sys.stderr); sys.exit(3)"
        result, _, _ = await self.run_script(script)
        self.assertEqual((result.success, result.exit_code), (False, 3))
        self.assertIn("out", result.output)
        self.assertIn("bad", result.output)


unittest.main()
