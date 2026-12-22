import asyncio
import json
from unittest import mock

import httpx
import openai

from agent import trace
from tests.helpers import AgentTestCase, finish, full_response, text, tool_call, usage
from config.config import ModelConfig


class TraceTests(AgentTestCase):
    def lines(self) -> list[dict]:
        files = list((self.data / "traces").glob("*.jsonl"))
        self.assertEqual(len(files), 1)
        content = files[0].read_text("utf-8").splitlines()
        return [json.loads(line) for line in content]

    async def test_a_run_can_be_followed(self):
        (self.cwd / "a.txt").write_text("hello", encoding="utf-8")
        await self.run_agent(
            [
                [text("Looking"), tool_call("read_file", {"path": "a.txt"}), usage(110)],
                [text("Done"), finish("stop")],
            ],
            "what is in a.txt?",
        )

        lines = self.lines()
        self.assertEqual(
            [line["event"] for line in lines],
            ["run", "request", "reply", "tool", "request", "reply", "end"],
        )
        run, request, reply, tool, _, last_reply, end = lines
        self.assertEqual(run["message"], "what is in a.txt?")
        self.assertEqual(run["model"], "test/model")
        self.assertEqual(request["messages"], 2)
        self.assertEqual(reply["text"], "Looking")
        self.assertEqual(reply["usage"]["total_tokens"], 110)
        self.assertEqual(reply["calls"][0]["name"], "read_file")
        self.assertEqual(tool["name"], "read_file")
        self.assertTrue(tool["success"])
        self.assertIn("hello", tool["output"])
        self.assertIn("seconds", tool)
        self.assertEqual(last_reply["finish_reason"], "stop")
        self.assertEqual((end["status"], end["answer"]), ("completed", "Done"))
        self.assertTrue(all("time" in line for line in lines))

    async def test_errors_and_summaries_are_in_it(self):
        request = httpx.Request("POST", "http://x")
        error = openai.APIError("model is down", request, body=None)
        config = self.config(model=ModelConfig(name="test/model", context_window=12_000))
        await self.run_agent(
            [[text("word " * 5_000)], full_response("SHORT"), error],
            "one",
            "two",
            config=config,
        )
        lines = {line["event"]: line for line in self.lines()}
        self.assertIn("SHORT", lines["summary"]["text"])
        self.assertIn("model is down", lines["reply"]["error"])
        self.assertEqual(lines["again"]["why"], "retryable")
        self.assertEqual(lines["end"]["status"], "failed")
        self.assertIn("model is down", lines["end"]["reason"])

    async def test_ctrl_c_is_in_it(self):
        with self.assertRaises(asyncio.CancelledError):
            await self.run_agent([[text("Hm"), asyncio.CancelledError()]])
        last = self.lines()[-1]
        self.assertEqual((last["event"], last["status"]), ("end", "cancelled"))

    async def test_the_key_is_never_in_it(self):
        config = self.config(model=ModelConfig(name="test/model", api_key="sk-se\"cret"))
        await self.run_agent([[text("The key is sk-se\"cret")]], config=config)
        self.assertNotIn("cret", json.dumps(self.lines()))

    async def test_it_can_be_turned_off(self):
        await self.run_agent([[text("Hi")]], config=self.config(trace=False))
        self.assertFalse((self.data / "traces").exists())

    async def test_a_full_disk_does_not_stop_the_agent(self):
        with (
            mock.patch.object(trace, "open", side_effect=OSError("disk full"), create=True),
            self.assertLogs("agent.trace", "WARNING") as logs,
        ):
            events, _, _ = await self.run_agent([[text("Hi")]])
        self.assertEqual(events[-1].data["response"], "Hi")
        self.assertEqual(len(logs.output), 1)

    async def test_old_traces_are_removed(self):
        folder = self.data / "traces"
        folder.mkdir()
        for number in range(trace.KEPT_FILES + 5):
            (folder / f"20200101_{number:06}_old.jsonl").write_text("{}")
        (folder / "notes.txt").write_text("mine")
        await self.run_agent([[text("Hi")]])

        names = sorted(file.name for file in folder.glob("*.jsonl"))
        self.assertEqual(len(names), trace.KEPT_FILES)
        self.assertNotIn("20200101_000000_old.jsonl", names)
        self.assertFalse(names[-1].endswith("old.jsonl"))
        self.assertTrue((folder / "notes.txt").exists())
