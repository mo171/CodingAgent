"""The bytes of a stream through the real client, and the player that keeps them honest."""

import contextlib
import copy
import io
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import tempfile
import unittest
from unittest import mock

import httpx

from config.config import Config
from tests import replay
from tests.helpers import Pieces, to_chunk, to_stream
from tests.replay import Exchange, Recording, Suspicious, find_differences, load, play, save

HOME = PureWindowsPath("C:/Users/jane.doe")
KEY = 'k3y-"with\\quotes'
HELLO = [{"role": "user", "content": "hello"}]


def make(name="sample", lines=("data: [DONE]", ""), content="hello", **changes) -> Recording:
    body = {"model": "m", "stream": True, "messages": [{"role": "user", "content": content}]}
    body["stream_options"] = {"include_usage": True}
    headers = {"content-type": "text/event-stream"}
    exchange = Exchange("POST", "/v1/chat/completions", body, 200, headers, list(lines))
    values = {"about": "a test", "source": replay.CONSTRUCTED, "exchanges": [exchange], "expect": {}}
    return Recording(name=name, **{**values, **changes})


class RecordedTests(unittest.IsolatedAsyncioTestCase):
    maxDiff = None

    async def test_every_recording_is_read_as_expected(self):
        files = sorted(replay.RECORDINGS.iterdir())
        self.assertGreaterEqual(len(files), 9)
        for file in files:
            with self.subTest(file.name):
                self.assertEqual(file.suffix, ".json")
                recording, reply = await replay.play_again(file.stem)
                self.assertTrue(recording.expect, "it expects nothing")
                by_hand = recording.source == replay.CONSTRUCTED
                self.assertEqual(file.stem.startswith("constructed-"), by_hand)
                self.assertEqual(reply.summary(), recording.expect)

    async def test_no_recording_holds_a_secret(self):
        for file in replay.RECORDINGS.iterdir():
            with self.subTest(file.name):
                self.assertEqual(replay.find_secrets(file.read_text("utf-8"), [], Path.home()), [])


    async def test_options_that_are_refused_are_left_out(self):
        for status in (400, 422):
            with self.subTest(status):
                recording = load("constructed-refused-stream-options")
                recording.exchanges[0].status = status
                with replay.Player(recording) as player:
                    messages = recording.exchanges[0].body["messages"]
                    reply = await replay.ask(player.client(), messages)
                self.assertEqual(reply.text, "Hi")


class PlayerTests(unittest.IsolatedAsyncioTestCase):
    """What would make a recording worthless fails, although the client handles errors."""

    async def test_a_recording_that_is_missing(self):
        with self.assertRaisesRegex(AssertionError, "no recording nowhere.*--record nowhere"):
            play("nowhere")

    async def test_a_request_that_does_not_match(self):
        recording = make()
        for messages, tools, place in (
            ([{"role": "user", "content": "hallo"}], None, r"messages\[0\].content: recorded \"hello\", sent \"hallo\""),
            ([*HELLO, *HELLO], None, "messages: recorded"),
            (HELLO, [{"name": "x"}], "tools is new"),
        ):
            with self.subTest(place):
                with self.assertRaisesRegex(AssertionError, place):
                    with replay.Player(recording) as player:
                        reply = await replay.ask(player.client(), messages, tools)
                        self.assertEqual(reply.stop, "retryable")  # nobody would notice

    async def test_a_mismatch_is_named_also_if_the_test_fails_because_of_it(self):
        with self.assertRaisesRegex(AssertionError, "another request"):
            with replay.Player(make(content="other")) as player:
                reply = await replay.ask(player.client(), HELLO)
                self.assertEqual(reply.text, "something")

    async def test_a_recording_that_was_not_used(self):
        with self.assertRaisesRegex(AssertionError, "1 recorded requests were never sent"):
            with replay.Player(make()):
                pass

    async def test_a_request_too_many_does_not_reach_the_network(self):
        with self.assertRaisesRegex(AssertionError, "one request too many"):
            with replay.Player(make()) as player:
                client = player.client()
                with mock.patch.object(httpx.AsyncHTTPTransport, "handle_async_request") as network:
                    await replay.ask(client, HELLO)
                    await replay.ask(client, HELLO)
                    network.assert_not_called()

    async def test_another_error_is_not_covered(self):
        with self.assertRaises(KeyError):
            with replay.Player(make()):
                raise KeyError("a mistake in the test")

    def test_differences_are_named_by_place(self):
        recorded = {"a": 1, "b": [{"c": "x"}], "d": None}
        self.assertEqual(find_differences(recorded, copy.deepcopy(recorded)), [])
        found = find_differences(recorded, {"a": 1.0, "b": [{"c": "y"}], "e": 2})
        self.assertEqual(
            found,
            ["body.a: recorded 1, sent 1.0", 'body.b[0].c: recorded "x", sent "y"',
             "body.d is missing", "body.e is new: 2"],
        )

    def test_a_damaged_file_is_no_recording(self):
        good = json.loads(make().to_text())
        exchange = good["exchanges"][0]
        damaged = {
            "cut": make().to_text()[:200],
            "empty": "",
            "a list": "[]",
            "a misspelled field": {**good, "expected": {}},
            "no exchange": {**good, "exchanges": []},
            "another source": {**good, "source": "guessed"},
            "no response": {**good, "exchanges": [{"request": exchange["request"]}]},
            "a field in the response": {
                **good,
                "exchanges": [{**exchange, "response": {**exchange["response"], "x": 1}}],
            },
        }
        with tempfile.TemporaryDirectory() as folder:
            for name, content in damaged.items():
                with self.subTest(name):
                    text = content if isinstance(content, str) else json.dumps(content)
                    (Path(folder) / "bad.json").write_text(text, encoding="utf-8")
                    with self.assertRaisesRegex(AssertionError, "bad.json"):
                        load("bad", Path(folder))


class SecretTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def save(self, recording: Recording) -> str:
        return save(recording, self.folder, [KEY], HOME).read_text("utf-8")

    def test_what_is_known_is_replaced(self):
        secrets = {
            "nvidia": "nvapi-" + "a1B2" * 8,
            "openrouter": "sk-or-v1-" + "0f" * 16,
            "github": "ghp_" + "aB3" * 12,
            "aws": "AKIA" + "ABCD1234" * 2,
            "bearer": "Bearer " + "eyJhbGciOi.J9",
            "private": "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----",
            "configured": KEY,
            "folder": r"C:\Users\jane.doe\secret-project",
            "folder in git bash": "/c/Users/jane.doe/secret-project",
            "folder in json": json.dumps({"path": r"c:\users\Jane.Doe\secret-project"}),
        }
        for name, secret in secrets.items():
            for place in ("request", "reply"):
                with self.subTest(name, place=place):
                    name_ = f"{name.replace(' ', '-')}-{place}"
                    line = "data: " + json.dumps({"choices": [{"delta": {"content": secret}}]})
                    recording = make(name_, content=f"see {secret} here")
                    if place == "reply":
                        recording = make(name_, lines=[line, ""])
                    text = self.save(recording)
                    for part in (secret, json.dumps(secret)[1:-1], "MIIE", "ane.doe", "ane.Doe", "k3y"):
                        self.assertNotIn(part, text)
                    self.assertIn("see " if place == "request" else "content", text)
                    load(name_, self.folder)

    def test_the_home_folder_of_linux(self):
        recording = make(content="see /home/jane.doe/work")
        file = save(recording, self.folder, [], PurePosixPath("/home/jane.doe"))
        self.assertIn("see ~/work", file.read_text("utf-8"))

    def test_what_cannot_be_replaced_leaves_no_file(self):
        def pieces(*texts):
            chunks = [{"choices": [{"delta": {"content": text}}]} for text in texts]
            return [f"data: {json.dumps(chunk)}" for chunk in chunks]

        def calls(*texts):
            """Pieces of two parallel calls, by turns."""
            return [
                "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [
                    {"index": n % 2, "function": {"arguments": text}}]}}]})
                for n, text in enumerate(texts)
            ]

        for name, lines in {
            "a key in pieces": pieces("nvap", "i-a1B2", "c3D4e5F6"),
            "the configured key in pieces": pieces("it is k3y-\"wi", "th\\quotes"),
            "a key in one of two calls": calls("sk-", "x", "or-v1-0f0f0f0f", "y"),
            "a private key in pieces": pieces("-----BEGIN PRIV", "ATE KEY-----"),
            "the folder of somebody else": pieces("/home/", "max/work"),
            "another folder of a user": pieces("D:\\Users\\max\\work"),
            "the start of a key": pieces("nvapi-"),
        }.items():
            with self.subTest(name):
                with self.assertRaises(Suspicious) as caught:
                    self.save(make("bad", lines=lines))
                self.assertNotIn("a1B2", str(caught.exception))
                self.assertNotIn("k3y", str(caught.exception))
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_ordinary_text_is_kept(self):
        content = "The task-list: risk-free, a bearer token is asked for in users/home.py"
        self.assertIn(content, self.save(make(content=content)))

    def test_nothing_is_replaced_by_accident(self):
        self.save(make())
        with self.assertRaises(FileExistsError):
            self.save(make())
        with self.assertRaises(ValueError):
            self.save(make("../outside"))


class RecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_what_is_recorded_can_be_played(self):
        body = to_stream(to_chunk({"content": "Grüße "}), to_chunk({"content": "👋"}, "stop"))
        seen = []

        def answer(request):
            seen.append(request.headers["authorization"])
            # In the middle of a letter
            pieces = Pieces(body[:150], body[150:190], body[190:])
            headers = {"content-type": "text/event-stream", "set-cookie": "private"}
            return httpx.Response(200, headers=headers, stream=pieces)

        config = Config(model={"name": "m", "api_key": KEY, "base_url": "http://x.test/api/v1"})
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            file = await replay.record(
                "one", config, HELLO, transport=httpx.MockTransport(answer), folder=folder
            )
            text = file.read_text("utf-8")
            recording, reply = await replay.play_again("one", folder)

        self.assertEqual(seen, [f"Bearer {KEY}"])
        self.assertNotIn("Bearer", text)
        self.assertNotIn("private", text)
        self.assertEqual(recording.source, replay.RECORDED)
        self.assertEqual(recording.exchanges[0].path, "/api/v1/chat/completions")
        self.assertEqual("\n".join(recording.exchanges[0].lines).encode("utf-8"), body)
        self.assertEqual(reply.text, "Grüße 👋")
        self.assertEqual(reply.summary(), recording.expect)

    async def test_without_an_answer_there_is_no_file(self):
        def fail(request):
            raise httpx.ConnectError("no network")

        with tempfile.TemporaryDirectory() as name:
            with self.assertRaisesRegex(RuntimeError, "No answer came"):
                await replay.record(
                    "one", Config(), HELLO, transport=httpx.MockTransport(fail), folder=Path(name)
                )
            self.assertEqual(list(Path(name).iterdir()), [])


class CommandTests(unittest.TestCase):
    def test_the_command_asks_once_with_the_settings_of_the_user(self):
        config = Config(model={"name": "m"})
        asked = mock.AsyncMock(return_value=Path("one.json"))
        shown = io.StringIO()
        with (
            mock.patch("config.loader.load_config", return_value=config),
            mock.patch.object(replay, "record", asked),
            contextlib.redirect_stdout(shown),
        ):
            replay.main(["--record", "one", "--prompt", "hi", "--model", "other", "--tools"])
        name, used, messages, tools, stream = asked.await_args.args
        self.assertEqual((name, used.model_name, stream), ("one", "other", True))
        self.assertEqual(messages, [{"role": "user", "content": "hi"}])
        self.assertIn("read_file", [tool["name"] for tool in tools])
        self.assertIn("Read it before", shown.getvalue())


if __name__ == "__main__":
    unittest.main()
