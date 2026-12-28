from pathlib import Path
import re
import tempfile
import unittest

from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.read_file import ReadFileTool

LINE = re.compile(r"[ \t]*\d*[ \t:|]*value_(\d+) = compute\(alpha, beta, \d+\)")
CUT_OFF = re.compile(
    r"truncat|cut|omit|clipp|shorten|partial|incomplete|rest\b|remain|more|left out|skipp"
    r"|not (shown|included|displayed)|first|only|limit|too (large|long|big|many)",
    re.IGNORECASE,
)


class Check(unittest.IsolatedAsyncioTestCase):
    async def read(self, length=6000, **params):
        """The numbers of the lines that the model gets, and all else that it is told."""
        with tempfile.TemporaryDirectory() as folder:
            lines = [f"value_{n} = compute(alpha, beta, {n})" for n in range(1, length + 1)]
            Path(folder, "large.py").write_text("\n".join(lines), encoding="utf-8")
            tool = ReadFileTool(Config(cwd=folder))
            result = await tool.execute(
                ToolInvocation(params={"path": "large.py", **params}, cwd=Path(folder))
            )
        self.assertTrue(result.success, result.error)
        output = result.to_model_output()
        return [int(n) for n in LINE.findall(output)], LINE.sub("", output).strip()

    async def test_the_model_gets_the_first_part(self):
        shown, _ = await self.read()
        self.assertGreater(len(shown), 200)
        self.assertLess(len(shown), 6000)
        self.assertEqual(shown[:200], list(range(1, 201)))

    async def test_the_model_is_told_that_the_rest_was_cut_off(self):
        shown, told = await self.read()
        numbers = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", told)]
        # In words, or as "lines 1-1500 of 6000"
        says_range = shown[-1] in numbers and 6000 in numbers
        self.assertTrue(CUT_OFF.search(told) or says_range, f"It is only told: {told!r}")

    async def test_a_small_file_is_shown_whole(self):
        shown, told = await self.read(length=50)
        self.assertEqual(shown, list(range(1, 51)))
        self.assertNotRegex(told, CUT_OFF)

    async def test_a_part_can_still_be_read(self):
        shown, _ = await self.read(offset=5000, limit=3)
        self.assertEqual(shown, [5000, 5001, 5002])


if __name__ == "__main__":
    unittest.main()
