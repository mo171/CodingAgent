"""From the bytes of a stream to whole calls: how a provider cuts them must not matter."""

from dataclasses import dataclass, field
import json
import random
import unittest

import httpx
import openai

from client.llm_client import LLMClient, _describe
from client.response import RAW_ARGUMENTS_KEY, TokenUsage
from client.stop import (
    CUT_OFF,
    FINISHED,
    Stop,
    get_retry_after,
    read_error,
    read_finish_reason,
)
from config.config import Config
from tests.helpers import Pieces, WireModel, load_cases, to_chunk, to_stream
from tests.replay import Reply, ask

# An escape, letters of several bytes, and an emoji both as it is and as two escapes.
ARGUMENTS = '{"path": "a\\\\b\\n\\"é\\u00e9", "text": "ü👋\\ud83d\\udc4b", "n": -1.5e3}'


@dataclass
class StreamCase:
    why: str
    chunks: list[dict]
    stop: str
    text: str = ""
    calls: list[list] = field(default_factory=list)  # id (null: made up), name, arguments
    error: str | None = None
    usage: dict | None = None


def call_delta(**parts) -> dict:
    """Only what is given is sent, as providers do."""
    function = {key: parts.pop(key) for key in ("name", "arguments") if key in parts}
    unknown = set(parts) - {"index", "id"}
    assert not unknown, f"unknown: {unknown}"
    return {**parts, "function": function}


def write_chunk(short: dict) -> dict | str:
    """The chunk that a case describes in short."""
    short = dict(short)
    if "line" in short:
        chunk = short.pop("line")
    elif "raw" in short:
        chunk = to_chunk(**short.pop("raw"))
    elif "usage" in short:
        chunk = to_chunk(choices=[], usage=short.pop("usage"))
    else:
        delta = {}
        if "text" in short:
            delta["content"] = short.pop("text")
        if "call" in short:
            delta["tool_calls"] = [call_delta(**short.pop("call"))]
        elif "calls" in short:
            delta["tool_calls"] = [call_delta(**call) for call in short.pop("calls")]
        chunk = to_chunk(delta, short.pop("finish", None))
    assert not short, f"a chunk with unknown or too many parts: {short}"
    return chunk


class StreamTestCase(unittest.IsolatedAsyncioTestCase):
    maxDiff = None

    async def read(self, body: bytes | Pieces) -> Reply:
        client = LLMClient(Config())
        client._client = WireModel(body).client
        return await ask(client)


class StreamCases(StreamTestCase):
    async def test_every_form(self):
        for case in load_cases("stream", StreamCase):
            with self.subTest(case.why):
                reply = await self.read(to_stream(*map(write_chunk, case.chunks)))
                self.assertEqual((reply.stop, reply.text), (case.stop, case.text), reply.error)
                self.assertEqual(len(reply.calls), len(case.calls))
                for call, (id_, name, arguments) in zip(reply.calls, case.calls):
                    self.assertEqual((call["name"], call["arguments"]), (name, arguments))
                    self.assertEqual(call["id"], id_ or call["id"])
                    self.assertTrue(call["id"])
                ids = [call["id"] for call in reply.calls]
                self.assertEqual(len(set(ids)), len(ids))
                self.assertEqual(reply.usage, case.usage)
                if case.error is None:
                    self.assertIsNone(reply.error)
                else:
                    self.assertIn(case.error, reply.error)

    async def test_an_empty_body_is_an_empty_reply(self):
        for body in (b"", b"data: [DONE]\n\n", b"<html>busy</html>"):
            with self.subTest(body):
                self.assertEqual((await self.read(body)).stop, "empty")

    async def test_the_end_of_the_stream_may_be_missing(self):
        whole = to_stream(to_chunk({"content": "Hi"}), to_chunk(finish="stop"))
        for body in (
            whole.removesuffix(b"data: [DONE]\n\n"),
            whole.removesuffix(b"\n\ndata: [DONE]\n\n"),
            whole.replace(b"\n", b"\r\n"),
        ):
            with self.subTest(body[-20:]):
                reply = await self.read(body)
                self.assertEqual((reply.stop, reply.text), ("done", "Hi"))

    async def test_a_missing_reason_means_cut_off_once_the_provider_gave_one(self):
        with_reason = to_stream(to_chunk({"content": "Hi"}), to_chunk(finish="stop"))
        without = to_stream(to_chunk({"content": "Hi"}))
        model = WireModel(without, with_reason, without)
        client = LLMClient(Config())
        client._client = model.client
        stops = [(await ask(client)).stop for _ in range(3)]
        self.assertEqual(stops, ["done", "done", "cut_off"])

    async def test_letters_that_are_no_utf8_end_with_an_error(self):
        body = to_stream(to_chunk({"content": "caf@"})).replace(b"@", b"\xe9")
        reply = await self.read(body)
        self.assertEqual((reply.stop, reply.text), ("failed", ""))
        self.assertIn("UnicodeDecodeError", reply.error)


class CutTests(StreamTestCase):
    """The same reply, cut in every way, gives the same."""

    def reply(self, pieces: list[str], extra: tuple = ()) -> bytes:
        parts = [
            to_chunk({"content": "Look"}),
            to_chunk({"tool_calls": [call_delta(index=0, id="a", name="one", arguments="")]}),
            *(to_chunk({"tool_calls": [call_delta(index=0, arguments=p)]}) for p in pieces),
            *extra,
            to_chunk(finish="tool_calls"),
        ]
        return to_stream(*parts)

    async def assert_same(self, whole: Reply, body: bytes | Pieces) -> None:
        reply = await self.read(body)
        self.assertEqual(reply.events, whole.events)
        self.assertEqual(reply.calls, whole.calls)
        self.assertEqual((reply.stop, reply.text), (whole.stop, whole.text))

    async def test_the_arguments_are_cut_at_every_place(self):
        whole = await self.read(self.reply([ARGUMENTS]))
        self.assertEqual(whole.calls[0]["arguments"], json.loads(ARGUMENTS))
        self.assertEqual(whole.events[-1], ("arguments", "a", ARGUMENTS))
        for place in range(len(ARGUMENTS) + 1):
            with self.subTest(ARGUMENTS[:place]):
                await self.assert_same(
                    whole, self.reply([ARGUMENTS[:place], ARGUMENTS[place:]])
                )

    async def test_single_letters_and_pieces_of_any_size(self):
        whole = await self.read(self.reply([ARGUMENTS]))
        await self.assert_same(whole, self.reply(list(ARGUMENTS)))
        choose = random.Random(3)
        for _ in range(30):
            places = sorted(choose.choices(range(len(ARGUMENTS) + 1), k=choose.randint(1, 8)))
            pieces = [ARGUMENTS[a:b] for a, b in zip([0, *places], [*places, None])]
            with self.subTest(pieces):
                await self.assert_same(whole, self.reply(pieces))

    async def test_the_network_cuts_the_bytes_at_every_place(self):
        # The letters as bytes, and not as escapes of JSON.
        lines = [
            json.dumps(to_chunk({"content": "é👋"}), ensure_ascii=False),
            json.dumps(
                to_chunk({"tool_calls": [call_delta(index=0, id="a", name="one", arguments=ARGUMENTS)]}),
                ensure_ascii=False,
            ),
            json.dumps(to_chunk(finish="tool_calls")),
        ]
        body = "".join(f"data: {line}\r\n\r\n" for line in lines).encode("utf-8")
        whole = await self.read(body)
        self.assertEqual(whole.text, "é👋")
        self.assertEqual(whole.calls[0]["arguments"], json.loads(ARGUMENTS))
        for place in range(1, len(body)):
            reply = await self.read(Pieces(body[:place], body[place:]))
            if (reply.events, reply.calls, reply.stop) != (whole.events, whole.calls, whole.stop):
                self.fail(f"other, if cut after {body[:place][-30:]}")

    async def test_mixed_calls_in_any_order(self):
        """Any number of calls, their pieces shuffled between each other."""
        choose = random.Random(5)
        for round_ in range(40):
            wanted = {
                f"id{n}": (f"tool{n}", {"n": n, "text": choose.choice(["", "é\"", "a\\b", "}{"])})
                for n in range(choose.randint(1, 4))
            }
            queues = []
            for index, (id_, (name, arguments)) in enumerate(wanted.items()):
                raw = json.dumps(arguments)
                cut = choose.randint(0, len(raw))
                queues.append(
                    [call_delta(index=index, id=id_, name=name, arguments=raw[:cut]),
                     *(call_delta(index=index, arguments=letter) for letter in raw[cut:])]
                )
            deltas = []
            while queues := [queue for queue in queues if queue]:
                deltas.append(choose.choice(queues).pop(0))
            chunks = [to_chunk({"tool_calls": [delta]}) for delta in deltas]
            with self.subTest(round_):
                reply = await self.read(to_stream(*chunks, to_chunk(finish="tool_calls")))
                got = {call["id"]: (call["name"], call["arguments"]) for call in reply.calls}
                self.assertEqual(got, wanted)

    async def test_one_bad_call_does_not_lose_the_good_ones(self):
        good = json.dumps({"n": 1})
        for bad in ('{"n": 1', "[1]", "null", "nonsense", '{"n": 1}}'):
            for place in range(3):
                raw = [good, good]
                raw.insert(place, bad)
                deltas = [
                    call_delta(index=n, id=f"id{n}", name="one", arguments=text)
                    for n, text in enumerate(raw)
                ]
                with self.subTest(bad, place=place):
                    chunk = to_chunk({"tool_calls": deltas}, "tool_calls")
                    calls = [c["arguments"] for c in (await self.read(to_stream(chunk))).calls]
                    self.assertEqual(calls.pop(place), {RAW_ARGUMENTS_KEY: bad})
                    self.assertEqual(calls, [{"n": 1}, {"n": 1}])

    async def test_a_reply_that_is_cut_is_never_a_whole_call(self):
        """The output limit, at every place of the arguments."""
        for place in range(1, len(ARGUMENTS)):
            deltas = [call_delta(index=0, id="a", name="one", arguments=ARGUMENTS[:place])]
            body = to_stream(to_chunk({"tool_calls": deltas}), to_chunk(finish="length"))
            reply = await self.read(body)
            self.assertEqual(reply.stop, "cut_off")
            self.assertEqual(reply.calls[0]["arguments"], {RAW_ARGUMENTS_KEY: ARGUMENTS[:place]})


class WholeReplyTests(StreamTestCase):
    """The form without a stream reads the same."""

    async def read_whole(self, message: dict, reason: str | None) -> Reply:
        choice = {"index": 0, "message": {"role": "assistant", **message}, "finish_reason": reason}
        body = {"id": "1", "object": "chat.completion", "created": 1, "model": "m", "choices": [choice]}
        client = LLMClient(Config())
        client._client = WireModel(json.dumps(body).encode(), kind="application/json").client
        return await ask(client, stream=False)

    async def test_text_and_calls(self):
        reply = await self.read_whole({"content": "Hi"}, "stop")
        self.assertEqual((reply.text, reply.stop, reply.usage), ("Hi", "done", None))
        calls = [
            {"id": "a", "type": "function", "function": {"name": "one", "arguments": raw}}
            for raw in ('{"n": 1}', '{"n": 1')
        ]
        reply = await self.read_whole({"content": None, "tool_calls": calls}, "tool_calls")
        self.assertEqual(
            [call["arguments"] for call in reply.calls],
            [{"n": 1}, {RAW_ARGUMENTS_KEY: '{"n": 1'}],
        )
        self.assertEqual(reply.stop, "tool_calls")
        self.assertEqual((await self.read_whole({"content": ""}, "stop")).stop, "empty")
        self.assertEqual((await self.read_whole({"content": "Hal"}, "length")).stop, "cut_off")


class UsageTests(unittest.TestCase):
    def test_every_number_is_added(self):
        total = TokenUsage(1, 2, 3, 4) + TokenUsage(10, 20, 30, 40)
        self.assertEqual(total, TokenUsage(11, 22, 33, 44))


class StopTests(unittest.TestCase):
    """Continues tests/test_stop.py: everything that is not known, and odd values."""

    REQUEST = httpx.Request("POST", "http://model.test")

    def error(self, status, body=None, headers=None):
        response = httpx.Response(status, request=self.REQUEST, headers=headers)
        return openai.APIStatusError("problem", response=response, body=body)

    def test_only_known_reasons_mean_done(self):
        self.assertFalse(FINISHED & CUT_OFF)
        for known in FINISHED | CUT_OFF:
            for odd in (known.upper(), f"{known} ", f" {known}", f"{known}s", known[:-1]):
                if odd in FINISHED | CUT_OFF:
                    continue
                with self.subTest(odd):
                    self.assertEqual(read_finish_reason(odd, True, True), Stop.FAILED)

    def test_every_status_has_a_meaning(self):
        for status in range(400, 600):
            expected = Stop.RETRYABLE if status >= 500 else Stop.FAILED
            if status in {401, 403}:
                expected = Stop.AUTH
            elif status in {408, 409, 425, 429}:
                expected = Stop.RETRYABLE
            with self.subTest(status):
                self.assertEqual(read_error(self.error(status), "problem"), expected)

    def test_a_request_that_is_too_long(self):
        for status in (400, 413, 422):
            with self.subTest(status):
                stop = read_error(self.error(status), "maximum context length is 8000 tokens")
                self.assertEqual(stop, Stop.OVERFLOW)

    def test_an_empty_account_is_no_matter_of_waiting(self):
        for text in ("insufficient_quota", "Insufficient credits", "insufficient balance"):
            self.assertEqual(read_error(self.error(429), text), Stop.FAILED)

    def test_odd_times_to_wait(self):
        for value, expected in {
            "0": 0, "1.5": 1.5, " 7 ": 7, "-3": 0, "": None, "soon": None, "7s": None,
            "1e3": 1000,
            # Acceptable: next_step() refuses to wait longer than a minute and says so.
            "inf": float("inf"),
            # Acceptable: no number is no wait, and the number of tries has a limit.
            "nan": 0,
        }.items():
            with self.subTest(value):
                wait = get_retry_after(self.error(429, headers={"retry-after": value}))
                self.assertEqual(wait, expected)

    def test_what_the_provider_behind_it_said(self):
        for raw, expected in {
            '{"error": {"message": "full"}}': "full",
            '{"detail": {"error": {"message": "deep"}}}': "deep",
            '{"error": ["a", "b"]}': "['a', 'b']",
            '{"error": {}}': '{"error": {}}',
            '{"other": 1}': '{"other": 1}',
            "[1]": "[1]",
            "plain": "plain",
            "{broken": "{broken",
        }.items():
            with self.subTest(raw):
                error = self.error(500, {"metadata": {"raw": raw}})
                self.assertEqual(_describe(error), f"problem (provider: {expected})")
        for body in (None, "text", [], {"metadata": None}, {"metadata": "x"}, {"metadata": {}}):
            with self.subTest(body):
                self.assertEqual(_describe(self.error(500, body)), "problem")


if __name__ == "__main__":
    unittest.main()
