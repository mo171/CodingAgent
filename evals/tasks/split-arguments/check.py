import os
import unittest

from fake_api import FakeApi, text, tool_fragment


class Check(unittest.IsolatedAsyncioTestCase):
    async def ask(self, pieces):
        with FakeApi([pieces]) as api:
            os.environ["BASE_URL"] = api.url
            from client.llm_client import LLMClient
            from config.config import Config

            client = LLMClient(Config())
            try:
                stream = client.chat_completion([{"role": "user", "content": "hi"}])
                events = [event async for event in stream]
            finally:
                await client.close()
        self.assertEqual([e.error for e in events if e.error], [])
        return [e.tool_call for e in events if e.type.name == "TOOL_CALL_COMPLETE"]

    async def test_arguments_in_pieces(self):
        pieces = ['{"path": ', '"src/', 'main.py", ', '"limit": 5}']
        calls = await self.ask(
            [tool_fragment("", "read_file", "a"), *(tool_fragment(p) for p in pieces)]
        )
        self.assertEqual([c.name for c in calls], ["read_file"])
        self.assertEqual(calls[0].arguments, {"path": "src/main.py", "limit": 5})

    async def test_two_calls_in_pieces(self):
        calls = await self.ask(
            [
                text("Reading both."),
                tool_fragment('{"path"', "read_file", "a", 0),
                tool_fragment('{"pat', "list_dir", "b", 1),
                tool_fragment(': "a.py"}', index=0),
                tool_fragment('h": "src"}', index=1),
            ]
        )
        self.assertEqual(
            [(c.name, c.arguments) for c in calls],
            [("read_file", {"path": "a.py"}), ("list_dir", {"path": "src"})],
        )

    async def test_arguments_in_one_piece(self):
        calls = await self.ask([tool_fragment('{"path": "a.py"}', "read_file", "a")])
        self.assertEqual(calls[0].arguments, {"path": "a.py"})


if __name__ == "__main__":
    unittest.main()
