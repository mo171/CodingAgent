import os
import unittest

from fake_api import FakeApi, text


class Check(unittest.IsolatedAsyncioTestCase):
    async def send(self, config, stream):
        from client.llm_client import LLMClient

        client = LLMClient(config)
        try:
            messages = [{"role": "user", "content": "hi"}]
            async for _ in client.chat_completion(messages, stream=stream):
                pass
        finally:
            await client.close()

    async def test_it_is_sent(self):
        from config.config import Config

        for value in (0, 0.3):
            with FakeApi([[text("Hello")]]) as api:
                os.environ["BASE_URL"] = api.url
                await self.send(Config(model={"name": "a/b", "temperature": value}), True)
            self.assertEqual(api.requests[0].get("temperature"), value)
            self.assertEqual(api.requests[0]["model"], "a/b")

    def test_name_and_temperature_are_two_settings(self):
        from config.config import Config

        config = Config(model={"name": "a/b", "temperature": 0.3})
        self.assertEqual((config.model_name, config.temperature), ("a/b", 0.3))
        config.temperature = 0.5
        self.assertEqual((config.model_name, config.temperature), ("a/b", 0.5))
        config.model_name = "c/d"
        self.assertEqual((config.model_name, config.temperature), ("c/d", 0.5))


unittest.main()
