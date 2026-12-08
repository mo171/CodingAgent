import asyncio
import unittest
from types import SimpleNamespace

from client.llm_client import LLMClient
from client.response import StreamEventType, TokenUsage


class FakeStream:
    def __aiter__(self):
        async def chunks():
            yield SimpleNamespace(
                usage=SimpleNamespace(
                    prompt_tokens=5,
                    completion_tokens=2,
                    total_tokens=7,
                    prompt_tokens_details=None,
                ),
                choices=[],
            )

        return chunks()


class FakeCompletions:
    async def create(self, **kwargs):
        return FakeStream()


class LLMClientTests(unittest.TestCase):
    def test_stream_reads_usage_from_usage_chunk(self):
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=FakeCompletions())
        )

        async def collect_events():
            return [
                event
                async for event in LLMClient()._stream_response(client, {})
            ]

        events = asyncio.run(collect_events())

        self.assertEqual(events[-1].type, StreamEventType.MESSAGE_COMPLETE)
        self.assertEqual(
            events[-1].usage,
            TokenUsage(prompt_tokens=5, completion_tokens=2, total_tokens=7),
        )


if __name__ == "__main__":
    unittest.main()
