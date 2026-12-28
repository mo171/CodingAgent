import os
from pathlib import Path
import tempfile
import unittest

from fake_api import FakeApi, text, tool_call

LONG = "word " * 18_000  # about 18,000 tokens, and it fits into one result


def read(*numbers):
    """A reply that asks for these files at once."""
    calls = [tool_call("read_file", {"path": f"{n}.txt"}, f"call_{n}") for n in numbers]
    for index, call in enumerate(calls):
        call["tool_calls"][0]["index"] = index
    return calls


class Check(unittest.IsolatedAsyncioTestCase):
    async def work(self, *requests):
        """Each request is a list of replies. Returns for each question to the model which
        files it gets in full."""
        from agent.agent import Agent
        from config.config import Config

        replies = [reply for request in requests for reply in [*request, [text("Done")]]]
        with (
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
            FakeApi(replies) as api,
        ):
            os.environ["BASE_URL"] = api.url
            for number in range(1, 13):
                Path(folder, f"{number}.txt").write_text(f"file {number}\n{LONG}", "utf-8")
            config = Config(cwd=folder, data_dir=Path(folder, "data"))
            async with Agent(config, lambda _: True) as agent:
                for _ in requests:
                    async for _ in agent.run("Look at these files"):
                        pass
        self.assertEqual(len(api.requests), len(replies))
        return [
            {
                int(message["tool_call_id"].removeprefix("call_"))
                for message in asked["messages"]
                if message["role"] == "tool" and LONG.strip() in message["content"]
            }
            for asked in api.requests
        ]

    async def test_old_results_go_during_the_first_request(self):
        *_, last = await self.work([read(n) for n in range(1, 7)])
        self.assertTrue(last.isdisjoint({1, 2}), last)

    async def test_the_model_gets_all_files_that_it_asks_for_at_once(self):
        seen = await self.work([read(1, 2, 3, 4, 5)])
        self.assertEqual(seen[1], {1, 2, 3, 4, 5})

    async def test_new_results_stay_while_old_ones_go(self):
        one_by_one = [read(n) for n in range(1, 5)]
        *_, last = await self.work([*one_by_one, read(5, 6, 7, 8, 9)])
        self.assertLessEqual({5, 6, 7, 8, 9}, last)
        self.assertNotIn(1, last)

    async def test_new_results_stay_in_a_later_request(self):
        seen = await self.work([read(1)], [read(2, 3, 4, 5, 6)])
        self.assertLessEqual({2, 3, 4, 5, 6}, seen[3])


if __name__ == "__main__":
    unittest.main()
