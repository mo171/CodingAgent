"""The gateway and the relay, against an invented upstream on this computer."""

import asyncio
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest import mock

from openai import AsyncOpenAI

from evals import gateway as gateway_module
from evals import relay
from evals.gateway import Gateway, Usage

KEY = "sk-real/secret-0123456789"
MODEL = "test/model:free"
USAGE = {
    "prompt_tokens": 100,
    "completion_tokens": 10,
    "total_tokens": 110,
    "prompt_tokens_details": {"cached_tokens": 40},
}


def event(value: Any) -> bytes:
    return b"data: " + json.dumps(value).encode() + b"\n\n"


def chunk(delta: dict[str, Any], reason: str | None = None) -> bytes:
    return event({"id": "x", "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]})


USAGE_ONLY = event({"id": "x", "choices": [], "usage": USAGE})
DONE = b"data: [DONE]\n\n"
STOP = chunk({}, "stop")


class Answer:
    """What the upstream sends. An Event among the pieces is waited for."""

    def __init__(self, pieces, status=200, kind="text/event-stream", headers=None, breaks=False):
        self.pieces = pieces
        self.status = status
        self.headers = {"Content-Type": kind, **(headers or {})}
        self.breaks = breaks


def whole(text: str = "Hello") -> Answer:
    message = {"role": "assistant", "content": text}
    body = {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": MODEL,
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": USAGE,
    }
    return Answer([json.dumps(body).encode()], kind="application/json")


def refusal(status: int, message: str = "refused", **headers: str) -> Answer:
    body = json.dumps({"error": {"message": message, "code": status}}).encode()
    return Answer([body], status, "application/json", headers)


class Upstream:
    """Gives the answers in turn, and the last one again and again. An answer can be a
    function of the request."""

    def __init__(self, *answers: Any):
        self.answers = list(answers)
        self.bodies: list[bytes] = []
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.left = threading.Event()  # the gateway hung up
        lock = threading.Lock()
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                data = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(data)
                with lock:
                    upstream.bodies.append(data)
                    upstream.requests.append(body)
                    upstream.headers.append({k.lower(): v for k, v in self.headers.items()})
                    many = len(upstream.answers) > 1
                    answer = upstream.answers.pop(0) if many else upstream.answers[0]
                self.close_connection = True
                if callable(answer):
                    answer = answer(body)
                if answer is None:  # hangs up without a word
                    return
                try:
                    self.give(answer)
                except OSError:
                    upstream.left.set()

            def give(self, answer: Answer) -> None:
                self.send_response(answer.status)
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for piece in answer.pieces:
                    if isinstance(piece, threading.Event):
                        self.wait(piece)
                    else:
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                if not answer.breaks:
                    self.wfile.write(b"0\r\n\r\n")

            def wait(self, event: threading.Event) -> None:
                self.connection.settimeout(0.02)
                for _ in range(500):
                    if event.is_set():
                        self.connection.settimeout(None)
                        return
                    with contextlib.suppress(TimeoutError):
                        if not self.connection.recv(1):
                            raise ConnectionError("The gateway hung up.")
                raise RuntimeError("Nobody set the event.")

            def log_message(self, *arguments: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}/v1"

    def __enter__(self) -> "Upstream":
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *error: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


class Clock:
    """Time that passes only when somebody sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        # A rest that is lost in the rounding would stop this clock, and whoever waits for a
        # time would wait for ever. A real one always goes on.
        self.now = max(self.now + seconds, math.nextafter(self.now, math.inf))
        await asyncio.sleep(0)


def request(text: str = "Hi", stream: bool = True, **more: Any) -> dict[str, Any]:
    messages = [{"role": "system", "content": "Be good."}, {"role": "user", "content": text}]
    return {"model": MODEL, "messages": messages, "stream": stream, **more}


def send(port: int, path: str, body: Any = None, method: str = "POST") -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    connection.request(method, path, data, {"Authorization": "Bearer from-the-client"})
    return connection.getresponse()


def read_lines(file: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in file.read_bytes().split(b"\n")[:-1]]


def get_calls(file: Path) -> list[dict[str, Any]]:
    return [line for line in read_lines(file) if line["kind"] == "call"]


class GatewayCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.file = self.folder / "gateway.jsonl"
        self.clock = Clock()

    def start(self, *answers: Any, **options: Any) -> None:
        """An upstream, a gateway and one trial."""
        self.upstream = self.enter(Upstream(*answers))
        options = {"clock": self.clock, "sleep": self.clock.sleep, **options}
        self.gateway = self.enter(Gateway(self.upstream.url, KEY, MODEL, **options))
        self.token = self.gateway.open_trial("trial-1", self.file)

    def enter(self, manager: Any) -> Any:
        manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return manager

    def ask(self, body: Any = None, token: str | None = None) -> http.client.HTTPResponse:
        path = f"/{token or self.token}/v1/chat/completions"
        return send(self.gateway.port, path, request() if body is None else body)

    def ask_in_background(self) -> threading.Thread:
        def ask() -> None:
            with contextlib.suppress(OSError, http.client.HTTPException):
                self.ask().read()

        thread = threading.Thread(target=ask)
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread

    def close(self) -> tuple[Usage, dict[str, Any]]:
        """The usage of the trial, and its only call."""
        usage = self.gateway.close_trial(self.token)
        [call] = get_calls(self.file)
        return usage, call

    def wait_for(self, condition) -> None:
        for _ in range(500):
            if condition():
                return
            time.sleep(0.01)
        self.fail("It did not happen.")


class PassingOnTests(GatewayCase):
    def test_a_stream_arrives_byte_by_byte_as_it_was_sent(self):
        text = "Grüße 🎉"
        stream = b"".join(
            [
                b": keep alive\n\n",
                chunk({"role": "assistant", "content": ""}),
                chunk({"reasoning_content": "Hm. "}),
                chunk({"content": text}).replace(b"\n\n", b"\r\n\r\n"),
                b"event: odd\ndata: not json\n\n",
                'data: {"choices":[{"index":0,"delta":{"content":"é"}}]}\n\n'.encode(),
                STOP,
                USAGE_ONLY,
                DONE,
            ]
        )
        for size in (1, 7, 100, len(stream)):
            with self.subTest(size=size):
                self.file = self.folder / f"{size}.jsonl"
                pieces = [stream[i : i + size] for i in range(0, len(stream), size)]
                self.start(Answer(pieces))
                body = request(stream_options={"include_usage": True})
                response = self.ask(body)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
                self.assertEqual(response.read(), stream)
                usage, call = self.close()
                self.assertEqual(self.upstream.requests, [body])
                self.assertEqual(call["reply"]["text"], text + "é")
                self.assertEqual(call["reply"]["reasoning"], "Hm. ")
                self.assertEqual(call["reply"]["finish_reason"], "stop")
                self.assertIn("1 piece", call["error"])  # the one that is no JSON
                self.assertIsNone(call["error_kind"])
                self.assertEqual(usage.cached_tokens, 40)

    def test_pieces_are_not_held_back(self):
        more = threading.Event()
        first = chunk({"content": "a"})
        self.start(Answer([first, more, STOP, DONE]))
        response = self.ask()
        self.assertEqual(response.read(len(first)), first)
        more.set()
        self.assertEqual(response.read(), STOP + DONE)

    def test_usage_is_added_and_hidden(self):
        with_text = event(
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": USAGE}
        )
        for ends in ([STOP, USAGE_ONLY], [with_text]):
            for options in ({}, {"stream_options": {"include_usage": False, "other": 1}}):
                with self.subTest(ends=len(ends), options=options):
                    self.file = self.folder / f"{len(ends)}{len(options)}.jsonl"
                    self.start(Answer([chunk({"content": "a"}), *ends, DONE]))
                    data = self.ask(request(**options)).read()
                    self.assertEqual(data, chunk({"content": "a"}) + ends[0] + DONE)
                    sent = self.upstream.requests[0]["stream_options"]
                    asked = options.get("stream_options", {})
                    self.assertEqual(sent, {**asked, "include_usage": True})
                    usage, call = self.close()
                    self.assertEqual((usage.prompt_tokens, usage.completion_tokens), (100, 10))
                    self.assertEqual(usage.without_usage, 0)
                    # The record shows what the client asked, not what was added.
                    self.assertEqual(call["options"], {"stream": True, **options})

    def test_an_upstream_that_refuses_the_usage_option(self):
        def answer(body):
            if "stream_options" in body:
                return refusal(400, "Unknown field: stream_options")
            return Answer([chunk({"content": "a"}), STOP, DONE])

        self.start(answer)
        for _ in range(2):
            self.assertEqual(self.ask().read(), chunk({"content": "a"}) + STOP + DONE)
        usage = self.gateway.close_trial(self.token)
        self.assertEqual([call["attempts"] for call in get_calls(self.file)], [2, 1])
        self.assertEqual(usage.without_usage, 2)
        self.assertEqual(usage.errors, {})

    def test_a_reply_in_one_piece(self):
        answer = whole()
        self.start(answer)
        response = self.ask(request(stream=False, temperature=0.5))
        self.assertEqual(response.read(), answer.pieces[0])
        self.assertNotIn("stream_options", self.upstream.requests[0])
        usage, call = self.close()
        self.assertEqual(
            call["reply"], {"text": "Hello", "reasoning": "", "calls": [], "finish_reason": "stop"}
        )
        self.assertEqual(
            call["usage"],
            {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, "cached_tokens": 40},
        )
        self.assertEqual(call["options"], {"stream": False, "temperature": 0.5})
        self.assertEqual(usage, Usage(1, 100, 10, 40))

    def test_tool_calls_are_put_together(self):
        def part(index, arguments, id=None, name=None):
            call = {"function": {"arguments": arguments}}
            call |= {} if index is None else {"index": index}
            call |= {"id": id} if id else {}
            call["function"] |= {"name": name} if name else {}
            return chunk({"tool_calls": [call]})

        two = [
            {"id": "a", "name": "read", "arguments": '{"x": 1}'},
            {"id": "b", "name": "grep", "arguments": "{}"},
        ]
        for name, second in (("own index", 1), ("always 0", 0), ("none", None)):
            with self.subTest(name):
                self.file = self.folder / f"{name}.jsonl"
                first = None if second is None else 0
                parts = [
                    part(first, '{"x"', "a", "read"),
                    part(first, ": 1}"),
                    part(second, "{}", "b", "grep"),
                ]
                self.start(Answer([*parts, chunk({}, "tool_calls"), DONE]))
                self.ask().read()
                self.assertEqual(self.close()[1]["reply"]["calls"], two)

    def test_the_real_client(self):
        pieces = [chunk({"content": "Hel"}), chunk({"content": "lo"}), STOP, USAGE_ONLY, DONE]
        self.start(Answer(pieces), whole())
        messages = request()["messages"]

        async def talk():
            url = f"http://127.0.0.1:{self.gateway.port}/{self.token}/v1"
            async with AsyncOpenAI(base_url=url, api_key="none", max_retries=0) as client:
                completions = client.chat.completions
                models = [model.id async for model in client.models.list()]
                text = ""
                async for piece in await completions.create(
                    model=MODEL, messages=messages, stream=True
                ):
                    self.assertTrue(piece.choices)
                    text += piece.choices[0].delta.content or ""
                reply = await completions.create(model=MODEL, messages=messages)
                return models, text, reply.choices[0].message.content

        self.assertEqual(asyncio.run(talk()), ([MODEL], "Hello", "Hello"))
        self.assertEqual(self.gateway.close_trial(self.token), Usage(2, 200, 20, 80))


class RefusalTests(GatewayCase):
    def assert_refused(self, response: http.client.HTTPResponse, status: int) -> None:
        self.assertEqual(response.status, status)
        error = json.loads(response.read())["error"]
        self.assertTrue(error["message"])
        self.assertIn("type", error)
        self.assertEqual(self.upstream.requests, [])

    def test_other_models(self):
        self.start(whole())
        for change in (
            {"model": "openai/expensive"},
            {"model": None},
            {"models": [MODEL, "openai/expensive"]},
        ):
            self.assert_refused(self.ask(request() | change), 400)
        usage = self.gateway.close_trial(self.token)
        self.assertEqual(usage.errors, {"request": 3})
        self.assertEqual(usage.without_usage, 0)
        self.assertEqual([call["status"] for call in get_calls(self.file)], [400] * 3)

    def test_what_costs_money_or_leads_to_the_web(self):
        self.start(whole())
        changes = (
            {"plugins": [{"id": "web"}]},
            {"web_search_options": {}},  # an empty one switches it on
            {"web_search": True},
            {"preset": "mine"},  # can bring another model and plugins
            {"tools": [{"type": "function", "function": {"name": "a"}}, {"type": "web_search"}]},
            {"tools": [{"type": "openrouter:web_search"}]},
            {"tools": [{"function": {"name": "a"}}]},
            {"tools": {"type": "web_search"}},
        )
        for change in changes:
            with self.subTest(change):
                self.assert_refused(self.ask(request() | change), 400)
        fine = {"tools": [{"type": "function", "function": {"name": "a"}}], "plugins": None}
        self.assertEqual(self.ask(request(stream=False, **fine)).status, 200)
        self.assertEqual(self.gateway.close_trial(self.token).errors, {"request": len(changes)})

    def test_the_model_that_is_checked_is_the_one_that_is_sent(self):
        self.start(whole())
        twice = json.dumps(request()).replace("{", '{"model": "openai/expensive", ', 1)
        self.assertEqual(self.ask(twice.encode()).status, 200)
        self.assertNotIn(b"expensive", self.upstream.bodies[0])

    def test_a_body_that_makes_no_sense(self):
        self.start(whole())
        no_messages = json.dumps({"model": MODEL}).encode()
        for body in (b"", b"{", b"\xff\xfe", b"[]", no_messages, b"[" * 200_000):
            self.assert_refused(self.ask(body), 400)
        self.gateway.close_trial(self.token)
        self.assertEqual(len(get_calls(self.file)), 6)

    def test_other_paths(self):
        self.start(whole())
        for method, path in (
            ("GET", "/v1/chat/completions"),
            ("GET", "/v1/files"),
            ("DELETE", "/v1/models"),
            ("POST", "/v1/embeddings"),
            ("POST", "/v1/chat/completions/../../keys"),
            ("POST", "//v1/chat/completions"),
        ):
            with self.subTest(path):
                response = send(self.gateway.port, f"/{self.token}{path}", request(), method)
                self.assert_refused(response, 404)
        # An agent that asks for something else in vain must not look like a silent one.
        self.assertEqual(self.gateway.close_trial(self.token).errors, {"request": 3})

    def test_tokens(self):
        self.start(whole())
        port = self.gateway.port
        for path in ("/", "/v1/chat/completions", "/guess/v1/chat/completions", "/guess/v1/models"):
            self.assert_refused(send(port, path, request()), 403)
        self.gateway.close_trial(self.token)
        self.assert_refused(self.ask(), 403)
        self.assert_refused(send(port, f"/{self.token}/v1/models", method="GET"), 403)
        with self.assertRaises(ValueError):
            self.gateway.close_trial(self.token)
        with self.assertRaises(ValueError):
            self.gateway.usage(self.token)
        self.assertEqual(self.file.read_bytes(), b"")
        self.assertGreaterEqual(len(self.token), 20)

    def test_the_models(self):
        self.start(whole())
        response = send(self.gateway.port, f"/{self.token}/v1/models", method="GET")
        self.assertEqual([m["id"] for m in json.loads(response.read())["data"]], [MODEL])
        self.assertEqual(self.gateway.close_trial(self.token), Usage())

    def test_old_records_are_not_mixed_with_new_ones(self):
        self.start(whole())
        old = self.folder / "old.jsonl"
        old.write_text("old\n")
        with self.assertRaises(FileExistsError):
            self.gateway.open_trial("again", old)


class FloodTests(GatewayCase):
    """A container must not be able to fill the memory of the host."""

    def connect(self, path: str = "", length: int = 1_000_000_000) -> socket.socket:
        """A client that sends its headers, if any, and no body yet."""
        client = socket.create_connection(("127.0.0.1", self.gateway.port), 5)
        self.addCleanup(client.close)
        if path:
            head = f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n"
            client.sendall(head.encode())
        return client

    def read_all(self, client: socket.socket) -> bytes:
        data = b""
        with contextlib.suppress(ConnectionError):
            while piece := client.recv(65536):
                data += piece
        return data

    @property
    def path(self) -> str:
        return f"/{self.token}/v1/chat/completions"

    def limit(self, **values: Any) -> None:
        patch = mock.patch.multiple(gateway_module, **values)
        patch.start()
        self.addCleanup(patch.stop)

    def test_token_and_path_are_checked_before_the_body(self):
        self.start(whole())
        for path, status in (
            ("/guess/v1/chat/completions", b" 403 "),
            (f"/{self.token}/v1/embeddings", b" 404 "),
        ):
            with self.subTest(path):
                self.assertIn(status, self.read_all(self.connect(path)).split(b"\r\n")[0])
        self.assertEqual(self.gateway.close_trial(self.token).errors, {"request": 1})

    def test_a_client_that_still_sends_gets_the_refusal(self):
        self.start(whole())
        client = self.connect("/guess/v1/chat/completions", 5_000_000)
        client.sendall(b"x" * 5_000_000)
        self.assertIn(b" 403 ", self.read_all(client))

    def test_one_that_sends_on_and_on_is_cut_off(self):
        self.limit(LINGER_SEC=0.2)
        self.start(whole())
        client = self.connect("/guess/v1/chat/completions")
        with self.assertRaises(OSError):
            for _ in range(500):
                client.sendall(b"x" * 1000)
                time.sleep(0.01)

    def test_a_body_that_is_too_large(self):
        self.limit(MAX_BODY=100_000)
        self.start(whole())
        self.assertEqual(self.ask(request("x" * 200_000)).status, 413)
        self.assertEqual(self.close()[1]["error_kind"], "request")

    def test_headers_and_body_have_a_limit_in_time(self):
        self.limit(HEAD_SEC=0.2, BODY_SEC=0.2)
        self.start(whole())
        self.assertEqual(self.read_all(self.connect()), b"")
        self.assertIn(b" 408 ", self.read_all(self.connect(self.path)))
        usage, call = self.close()
        self.assertEqual((call["error_kind"], call["status"]), ("request", 408))
        self.assertEqual(usage.without_usage, 0)

    def test_the_wait_for_the_model_has_no_such_limit(self):
        self.limit(HEAD_SEC=0.2, BODY_SEC=0.2)
        more = threading.Event()
        self.start(Answer([more, STOP, DONE]))
        threading.Timer(0.6, more.set).start()
        self.assertEqual(self.ask().read(), STOP + DONE)

    def test_a_client_that_leaves_in_its_body(self):
        self.start(whole())
        self.connect(self.path).close()
        self.wait_for(lambda: self.gateway.usage(self.token).requests)
        self.assertEqual(self.close()[1]["error_kind"], "client_gone")

    def test_calls_of_one_trial(self):
        self.limit(MAX_CALLS=2)
        self.start(whole())
        other = self.gateway.open_trial("other", self.folder / "other.jsonl")
        open_calls = [self.connect(self.path) for _ in range(2)]
        self.wait_for(lambda: len(self.gateway._trials[self.token].running) == 2)
        self.assertEqual(self.ask().status, 429)
        self.assertEqual(self.ask(token=other).status, 200)  # others do not suffer
        for client in open_calls:
            client.close()
        self.wait_for(lambda: self.gateway.usage(self.token).requests == 3)
        self.assertEqual(self.ask().status, 200)
        errors = self.gateway.close_trial(self.token).errors
        # Not "rate_limit": that would excuse the agent and repeat the trial.
        self.assertEqual(errors, {"request": 1, "client_gone": 2})

    def test_connections_in_all(self):
        self.limit(MAX_CONNECTIONS=3)
        self.start(whole())
        clients = [self.connect() for _ in range(3)]
        self.wait_for(lambda: len(self.gateway._connections) == 3)
        with self.assertLogs("evals.gateway", "WARNING"):
            self.assertEqual(self.read_all(self.connect()), b"")
        clients[0].close()
        self.wait_for(lambda: len(self.gateway._connections) == 2)
        self.assertEqual(self.ask().status, 200)


class AddressTests(GatewayCase):
    def test_it_listens_on_one_address_only(self):
        self.start(whole(), address="127.0.0.2")
        port = self.gateway.port
        with socket.create_connection(("127.0.0.2", port), 5) as client:
            client.sendall(f"GET /{self.token}/v1/models HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            self.assertIn(b" 200 ", client.recv(1000))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), 1)

    def test_it_never_listens_on_all(self):
        for address in ("", "0.0.0.0", "::"):
            with self.assertRaises(ValueError):
                Gateway("http://127.0.0.1:1/v1", KEY, MODEL, address=address)


class KeyTests(GatewayCase):
    def test_the_key_goes_only_to_the_upstream(self):
        escaped = KEY.replace("/", "\\/")
        stream = b"".join(
            [
                b": " + KEY.encode() + b"\n\n",
                chunk({"content": f"The key is {KEY}."}),
                chunk({"content": "here"}).replace(b"here", escaped.encode()),
                # In two pieces, so that only the whole text shows it.
                chunk({"reasoning": KEY[:9]}),
                chunk({"reasoning": KEY[9:]}),
                STOP,
                DONE,
            ]
        )
        self.start(
            Answer([bytes([b]) for b in stream]),
            whole(KEY),
            refusal(401, f"Wrong key {KEY}"),
            Answer([event({"error": {"message": KEY, "code": 400}})]),
            Answer([chunk({"content": "a"}), event({"error": {"message": KEY}})]),
            # Cut to a readable length, it would show the first half.
            Answer([(("x" * 990) + KEY).encode()], 500, "text/plain"),
        )
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.info("so that there is one")
            for _ in range(6):
                data = self.ask(request(f"Is it {KEY}?")).read().decode()
                self.assertTrue(data)
                self.assertNotIn(KEY[:12], data)
            usage = self.gateway.close_trial(self.token)
        self.assertEqual({h["authorization"] for h in self.upstream.headers}, {f"Bearer {KEY}"})
        written = self.file.read_text("utf-8")
        self.assertEqual(len(get_calls(self.file)), 6)
        self.assertIn("The key is ***.", written)
        for place in (written, *logs.output, repr(self.gateway), str(usage)):
            self.assertNotIn(KEY[:7], place)

    def test_a_key_that_does_not_fit_is_not_shown(self):
        for key in ("sk-\nsecret", "sk-secrét"):
            with self.assertRaises(ValueError) as caught:
                Gateway("http://127.0.0.1:1/v1", key, MODEL)
            self.assertNotIn("secr", str(caught.exception))

    def test_an_error_inside_does_not_show_it(self):
        self.start(whole())
        with mock.patch.object(gateway_module._Reply, "add", side_effect=OSError(KEY)):
            with self.assertLogs("evals.gateway") as logs:
                response = self.ask(request(stream=False))
                self.assertNotIn(KEY, response.read().decode())
        usage, call = self.close()
        self.assertEqual((response.status, call["error_kind"]), (500, "outage"))
        self.assertIn("***", call["error"])
        self.assertNotIn(KEY, "".join(logs.output) + str(usage))


class RetryTests(GatewayCase):
    good = Answer([chunk({"content": "a"}), STOP, USAGE_ONLY, DONE])

    def test_a_short_trouble_is_not_noticed(self):
        in_stream = Answer([b": wait\n\n", event({"error": {"message": "busy", "code": 429}}), DONE])
        for name, trouble in {
            "429": refusal(429),
            "502": refusal(502),
            "503": refusal(503),
            "504": refusal(504),
            "hangs up": lambda body: None,
            "breaks before the first piece": Answer([b": wait\n\n"], breaks=True),
            "says nothing": Answer([]),
            "an error as the first piece": in_stream,
        }.items():
            with self.subTest(name):
                self.file = self.folder / f"{name}.jsonl"
                self.clock = Clock()
                self.start(trouble, self.good)
                response = self.ask()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), chunk({"content": "a"}) + STOP + DONE)
                usage, call = self.close()
                self.assertEqual((call["attempts"], call["error_kind"]), (2, None))
                [pause] = self.clock.sleeps
                self.assertTrue(8 <= pause <= 15, pause)
                self.assertAlmostEqual(call["waited"], pause, 2)
                self.assertAlmostEqual(usage.waited, pause, 2)
                self.assertEqual((usage.requests, usage.errors), (1, {}))

    def test_a_reply_in_one_piece_that_breaks(self):
        self.start(Answer([b'{"choices"'], kind="application/json", breaks=True), whole())
        self.assertEqual(self.ask(request(stream=False)).status, 200)
        self.assertEqual(self.close()[1]["attempts"], 2)

    def test_patience_ends(self):
        self.start(refusal(429, "slow down"), patience=60)
        response = self.ask()
        self.assertEqual(response.status, 429)
        self.assertIn("slow down", json.loads(response.read())["error"]["message"])
        usage, call = self.close()
        self.assertEqual((call["error_kind"], call["status"]), ("rate_limit", 429))
        self.assertTrue(59 <= sum(self.clock.sleeps) <= 60.001, self.clock.sleeps)
        self.assertEqual(call["attempts"], len(self.clock.sleeps) + 1)
        self.assertEqual(usage.errors, {"rate_limit": 1})
        self.assertEqual(usage.last_error_kind, "rate_limit")
        self.assertIn("slow down", usage.last_error)
        self.assertEqual(usage.without_usage, 0)

    def test_nobody_there(self):
        with socket.create_server(("127.0.0.1", 0)) as taken:
            free = taken.getsockname()[1]
        with Gateway(f"http://127.0.0.1:{free}/v1", KEY, MODEL, patience=0) as gateway:
            token = gateway.open_trial("t", self.file)
            response = send(gateway.port, f"/{token}/v1/chat/completions", request())
            self.assertEqual(response.status, 502)
            self.assertIn("error", json.loads(response.read()))
            usage = gateway.close_trial(token)
        self.assertEqual((usage.errors, usage.without_usage), ({"outage": 1}, 0))

    def test_retry_after(self):
        cases = (("40", 40, 40), ("1", 8, 15), ("9999", 300, 300), ("soon", 8, 15))
        for value, least, most in cases:
            with self.subTest(value):
                self.file = self.folder / f"{value}.jsonl"
                self.clock = Clock()
                self.start(refusal(429, **{"Retry-After": value}), self.good)
                self.ask().read()
                [pause] = self.clock.sleeps
                self.assertTrue(least <= pause <= most, pause)

    def test_other_errors_are_passed_on_at_once(self):
        for status, kind in {
            400: "request",
            401: "auth",
            402: "auth",
            403: "auth",
            404: "outage",
            413: "request",
            500: "outage",
        }.items():
            with self.subTest(status):
                self.file = self.folder / f"{status}.jsonl"
                answer = refusal(status)
                self.start(answer)
                response = self.ask(request(stream=False))
                self.assertEqual((response.status, response.read()), (status, answer.pieces[0]))
                _, call = self.close()
                self.assertEqual((call["error_kind"], call["attempts"]), (kind, 1))
                self.assertEqual(self.clock.sleeps, [])

    def test_a_redirect_is_not_followed(self):
        with Upstream(whole()) as other:
            self.start(refusal(307, Location=f"{other.url}/chat/completions"))
            self.assertEqual(self.ask().status, 307)
            self.assertEqual(other.requests, [])


class UsageTests(GatewayCase):
    def test_only_the_last_call_decides_about_the_last_error(self):
        self.start(refusal(500), whole(), refusal(401))
        seen = []
        for _ in range(3):
            self.ask(request(stream=False)).read()
            self.wait_for(lambda: self.gateway.usage(self.token).requests == len(seen) + 1)
            seen.append(self.gateway.usage(self.token))
        self.assertEqual([u.last_error_kind for u in seen], ["outage", None, "auth"])
        self.assertIsNone(seen[1].last_error)
        self.assertEqual(seen[1].errors, {"outage": 1})  # a copy, and it is still counted
        self.assertEqual(self.gateway.close_trial(self.token), seen[2])

    def test_waiting_counts_while_it_goes_on(self):
        waiting = []

        async def sleep(seconds: float) -> None:
            waiting.append(seconds)
            await asyncio.Event().wait()

        self.start(refusal(429), sleep=sleep)
        for number in (1, 2):
            self.ask_in_background()
            self.wait_for(lambda: len(waiting) == number)
        self.assertEqual(self.gateway.usage(self.token).waited, 0)
        self.clock.now += 30
        # Two calls waited at the same time, but the agent lost these seconds once.
        self.assertEqual(self.gateway.usage(self.token).waited, 30)
        self.assertEqual(self.gateway.usage(self.token).requests, 0)
        usage = self.gateway.close_trial(self.token, grace=0)
        self.assertEqual((usage.waited, usage.errors), (30, {"client_gone": 2}))
        self.assertEqual([call["waited"] for call in get_calls(self.file)], [30, 30])


class BrokenTests(GatewayCase):
    def test_a_broken_stream_is_seen_as_it_is(self):
        self.start(Answer([chunk({"content": "half"}), b'data: {"cho'], breaks=True))
        response = self.ask()
        self.assertEqual(response.status, 200)
        with self.assertRaises(http.client.IncompleteRead) as caught:
            response.read()
        self.assertEqual(caught.exception.partial, chunk({"content": "half"}))
        usage, call = self.close()
        self.assertEqual((call["error_kind"], call["attempts"]), ("broken_stream", 1))
        self.assertEqual(call["reply"]["text"], "half")
        self.assertIsNotNone(call["first_piece"])
        self.assertEqual((usage.without_usage, usage.errors), (1, {"broken_stream": 1}))
        self.assertEqual(len(self.upstream.requests), 1)

    def test_a_stream_that_only_stops_or_reports_an_error_is_broken_too(self):
        half = chunk({"content": "half"})
        failed = event({"error": {"message": "provider died", "code": 502}})
        for pieces in ([half], [half, failed, DONE]):
            with self.subTest(len(pieces)):
                self.file = self.folder / f"{len(pieces)}.jsonl"
                self.start(Answer(pieces))
                self.assertEqual(self.ask().read(), b"".join(pieces))
                self.assertEqual(self.close()[1]["error_kind"], "broken_stream")

    def test_the_client_leaves(self):
        first = chunk({"content": "half"})
        for name, pieces in {"in the stream": [first], "before it": []}.items():
            with self.subTest(name):
                self.file = self.folder / f"{name}.jsonl"
                self.start(Answer([*pieces, threading.Event()]))
                path = f"/{self.token}/v1/chat/completions"
                client = http.client.HTTPConnection("127.0.0.1", self.gateway.port, timeout=20)
                client.request("POST", path, json.dumps(request()))
                if pieces:
                    response = client.getresponse()
                    self.assertEqual(response.read(len(first)), first)
                    response.close()
                else:
                    self.wait_for(lambda: self.upstream.requests)
                client.close()
                self.assertTrue(self.upstream.left.wait(5), "still read")
                usage, call = self.close()
                self.assertEqual(call["error_kind"], "client_gone")
                self.assertEqual(call["reply"]["text"], "half" if pieces else "")
                self.assertEqual(call["status"], 200 if pieces else None)
                self.assertEqual(usage.without_usage, 1)

    def test_a_client_that_leaves_after_the_end_got_everything(self):
        text = chunk({"content": "a"}) + STOP + DONE
        self.start(Answer([text, threading.Event()]))
        response = self.ask()
        self.assertEqual(response.read(len(text)), text)
        response.close()
        self.assertTrue(self.upstream.left.wait(5))
        self.assertIsNone(self.close()[1]["error_kind"])

    def test_a_trial_that_is_closed_ends_its_calls(self):
        self.start(Answer([chunk({"content": "half"}), threading.Event()]))
        response = self.ask()
        started = time.monotonic()
        usage = self.gateway.close_trial(self.token, grace=0.1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(usage.errors, {"client_gone": 1})
        self.assertTrue(self.upstream.left.wait(5))
        with self.assertRaises((http.client.IncompleteRead, OSError)):
            response.read()

    def test_closing_waits_for_a_call_that_is_about_to_end(self):
        more = threading.Event()
        self.start(Answer([chunk({"content": "a"}), more, STOP, USAGE_ONLY, DONE]))
        response = self.ask()
        threading.Timer(0.2, more.set).start()
        usage = self.gateway.close_trial(self.token)
        self.assertEqual((usage.errors, usage.prompt_tokens), ({}, 100))
        response.read()

    def test_leaving_the_gateway_ends_everything(self):
        self.upstream = self.enter(Upstream(Answer([threading.Event()])))
        with Gateway(self.upstream.url, KEY, MODEL) as self.gateway:
            self.token = self.gateway.open_trial("t", self.file)
            idle = socket.create_connection(("127.0.0.1", self.gateway.port))
            self.addCleanup(idle.close)
            asking = self.ask_in_background()
            self.wait_for(lambda: self.upstream.requests)
        asking.join(5)
        self.assertFalse(asking.is_alive())
        self.assertEqual(get_calls(self.file)[0]["error_kind"], "client_gone")

    def test_a_fault_inside_harms_one_call_only(self):
        self.start(whole())
        with mock.patch.object(gateway_module._Reply, "add", side_effect=RuntimeError("bug")):
            with self.assertLogs("evals.gateway"):
                self.assertEqual(self.ask(request(stream=False)).status, 500)
        self.assertEqual(self.ask(request(stream=False)).status, 200)
        usage = self.gateway.close_trial(self.token)
        self.assertEqual((usage.requests, usage.errors), (2, {"outage": 1}))
        self.assertIn("bug", get_calls(self.file)[0]["error"])

    def test_records_that_cannot_be_written_are_not_kept_quiet(self):
        self.start(whole())
        with mock.patch.object(gateway_module, "_hash", side_effect=OSError("disk full")):
            with self.assertLogs("evals.gateway"):
                self.assertEqual(self.ask(request(stream=False)).status, 200)
                with self.assertRaisesRegex(RuntimeError, "disk full"):
                    self.gateway.close_trial(self.token)


class ReplyTests(unittest.TestCase):
    """How the pieces of a reply become the record."""

    def test_the_reason_stays_and_a_second_reply_is_not_mixed_in(self):
        reply = gateway_module._Reply()
        pieces = (
            {"index": 0, "delta": {"content": "one"}, "finish_reason": "stop"},
            {"index": 0, "delta": {}, "finish_reason": None},
            {"index": 1, "delta": {"content": "OTHER"}, "finish_reason": "length"},
        )
        for choice in pieces:
            reply.add({"choices": [choice]})
        found = reply.as_dict()
        self.assertEqual((found["text"], found["finish_reason"]), ("one", "stop"))


class RecordTests(GatewayCase):
    def test_messages_are_written_once_and_before_their_use(self):
        self.start(whole())
        tools = [{"type": "function", "function": {"name": "read"}}]
        first = request(stream=False, tools=tools)
        answer = {"role": "assistant", "content": "Hello"}
        second = {**first, "messages": [*first["messages"], answer]}
        self.ask(first).read()
        self.wait_for(lambda: self.gateway.usage(self.token).requests == 1)
        self.ask(second).read()
        self.gateway.close_trial(self.token)
        lines = read_lines(self.file)
        kinds = [line["kind"] for line in lines]
        self.assertEqual(kinds, ["message", "message", "tools", "call", "message", "call"])
        known = {line["hash"]: line for line in lines if "hash" in line}
        for line, asked in zip([lines[3], lines[5]], [first, second]):
            self.assertEqual([known[h]["message"] for h in line["messages"]], asked["messages"])
            self.assertEqual(known[line["tools"]]["tools"], tools)
            self.assertEqual(line["trial"], "trial-1")
        self.assertEqual([lines[3]["id"], lines[5]["id"]], [1, 2])
        self.assertEqual(
            set(lines[3]),
            set(
                "kind id trial conversation started first_piece ended model messages tools options "
                "status reply usage error error_kind attempts waited".split()
            ),
        )
        self.assertRegex(lines[3]["started"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00$")
        self.assertLessEqual(lines[3]["started"], lines[3]["first_piece"])
        self.assertLessEqual(lines[3]["first_piece"], lines[3]["ended"])

    def test_the_hash_is_the_documented_one(self):
        # sha256 of {"content": "é", "role": "user"}
        value = {"role": "user", "content": "é"}
        self.assertEqual(gateway_module._hash(value), "3113cf42a149ca85")

    def test_parent_and_sub_agent_are_told_apart(self):
        self.start(whole())
        longer = request("Parent", stream=False)
        longer["messages"].append({"role": "user", "content": "And now?"})
        for body in (request("Parent", stream=False), request("Child", stream=False), longer):
            self.ask(body).read()
        self.gateway.close_trial(self.token)
        calls = sorted(get_calls(self.file), key=lambda call: call["id"])
        parent, child, again = [call["conversation"] for call in calls]
        self.assertEqual(parent, again)
        self.assertNotEqual(parent, child)
        self.assertRegex(parent, "^[0-9a-f]{16}$")

    def test_odd_characters_do_not_lose_the_record(self):
        text = "\ud83d \u2028 \x00 é"
        lone = b'data: {"choices":[{"index":0,"delta":{"content":"\\ud83d \xff"}}]}\n\n'
        self.start(Answer([lone, STOP, DONE]))
        self.assertEqual(self.ask(request(text)).read(), lone + STOP + DONE)
        self.assertEqual(self.upstream.requests[0]["messages"][1]["content"], text)
        _, call = self.close()
        self.assertEqual(call["reply"]["text"], "\ud83d \ufffd")
        messages = [line["message"] for line in read_lines(self.file) if "message" in line]
        self.assertIn(text, [message["content"] for message in messages])

    def test_many_trials_with_many_calls_at_once(self):
        def echo(body):
            text = body["messages"][1]["content"]
            pieces = [chunk({"content": text}), chunk({"content": "!" * 20_000})]
            return Answer([*pieces, STOP, USAGE_ONLY, DONE])

        self.start(echo, per_minute=1000)
        tokens = {
            n: self.gateway.open_trial(f"many-{n}", self.folder / f"{n}.jsonl") for n in range(4)
        }
        right = []

        def work(trial: int, number: int) -> None:
            for step in range(3):
                text = f"{trial}-{number}-{step}"
                right.append(text.encode() in self.ask(request(text), tokens[trial]).read())

        threads = [threading.Thread(target=work, args=(t, n)) for t in tokens for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(right, [True] * 48)
        for trial, token in tokens.items():
            usage = self.gateway.close_trial(token)
            self.assertEqual((usage.requests, usage.prompt_tokens, usage.errors), (12, 1200, {}))
            calls = get_calls(self.folder / f"{trial}.jsonl")
            self.assertEqual(sorted(call["id"] for call in calls), list(range(1, 13)))
            for call in calls:
                self.assertTrue(call["reply"]["text"].startswith(f"{trial}-"))
        self.assertEqual(self.gateway.close_trial(self.token), Usage())


class LimitTests(GatewayCase):
    def test_no_minute_has_too_many_requests(self):
        self.start(refusal(429), whole(), per_minute=5)
        started, times = self.clock(), []
        wait = self.gateway._limit.wait

        async def noted_wait():
            await wait()
            times.append(self.clock())

        self.gateway._limit.wait = noted_wait
        tokens = [self.token, self.gateway.open_trial("trial-2", self.folder / "2.jsonl")]
        threads = [
            threading.Thread(target=lambda n=n: self.ask(request(stream=False), tokens[n % 2]).read())
            for n in range(23)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        usage, other = [self.gateway.close_trial(token) for token in tokens]
        self.assertEqual((usage.requests, usage.errors), (12, {}))
        self.assertEqual((other.requests, other.errors), (11, {}))
        self.assertEqual(len(self.upstream.requests), 24)
        self.assertEqual(len(times), 24)  # the second try counts as well
        for early, late in zip(times, times[5:]):
            self.assertGreaterEqual(late - early, 60)
        # Time passes only while a call waits. Whose call that is depends on which thread
        # was faster, so the two together have to know of all of it.
        passed = self.clock() - started
        self.assertGreaterEqual(passed, 4 * 60)
        self.assertGreaterEqual(usage.waited + other.waited, passed - 0.001)

    def test_first_come_first_served(self):
        clock = Clock()
        limit = gateway_module._Limit(2, clock, clock.sleep)
        order = []

        async def go():
            async def one(n):
                await limit.wait()
                order.append(n)

            tasks = [asyncio.create_task(one(n)) for n in range(9)]
            await asyncio.sleep(0)
            tasks[4].cancel()  # one that gives up does not block the others
            await asyncio.gather(*tasks, return_exceptions=True)

        asyncio.run(go())
        self.assertEqual(order, [0, 1, 2, 3, 5, 6, 7, 8])


class RelayTests(GatewayCase):
    def start_relay(self, port: int) -> int:
        """Starts it in a thread and returns its port."""
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        starting = relay.start("127.0.0.1", port, "127.0.0.1", 0)
        server = asyncio.run_coroutine_threadsafe(starting, loop).result(5)

        async def end():
            server.close()
            await asyncio.sleep(0.05)  # the connections see it

        def stop():
            asyncio.run_coroutine_threadsafe(end(), loop).result(5)
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5)
            loop.close()

        self.addCleanup(stop)
        return server.sockets[0].getsockname()[1]

    def test_through_the_relay(self):
        more = threading.Event()
        first = chunk({"content": "a"})
        self.start(Answer([first, more, STOP, DONE]), Answer([first], breaks=True))
        port = self.start_relay(self.gateway.port)
        path = f"/{self.token}/v1/chat/completions"
        response = send(port, path, request("x" * 3_000_000))
        self.assertEqual(response.read(len(first)), first)
        more.set()
        self.assertEqual(response.read(), STOP + DONE)
        with self.assertRaises(http.client.IncompleteRead):
            send(port, path, request()).read()

    def test_a_client_that_leaves(self):
        self.start(Answer([chunk({"content": "a"}), threading.Event()]), whole())
        port = self.start_relay(self.gateway.port)
        path = f"/{self.token}/v1/chat/completions"
        response = send(port, path, request())
        response.read(5)
        response.close()
        self.assertTrue(self.upstream.left.wait(5))
        self.assertEqual(send(port, path, request(stream=False)).status, 200)
        usage = self.gateway.close_trial(self.token)
        self.assertEqual((usage.requests, usage.errors), (2, {"client_gone": 1}))

    def test_there_is_one_target_only(self):
        self.start(whole())
        port = self.start_relay(self.gateway.port)
        with Upstream(whole()) as other:
            target = other.url.removeprefix("http://").removesuffix("/v1")
            head = f"HTTP/1.1\r\nHost: {target}\r\n"
            for text in (
                f"CONNECT {target} {head}\r\n",
                f"POST {other.url}/chat/completions {head}Content-Length: 2\r\n\r\n{{}}",
            ):
                with socket.create_connection(("127.0.0.1", port), 5) as client:
                    client.sendall(text.encode())
                    self.assertIn(b" 403 ", client.recv(1000))
            self.assertEqual(other.requests, [])

    def test_no_gateway(self):
        with socket.create_server(("127.0.0.1", 0)) as taken:
            free = taken.getsockname()[1]
        port = self.start_relay(free)
        with mock.patch("sys.stderr"):
            for _ in range(2):  # it goes on
                with socket.create_connection(("127.0.0.1", port), 10) as client:
                    self.assertEqual(client.recv(10), b"")

    def test_it_needs_a_target(self):
        command = [sys.executable, relay.__file__]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("relay.py <host> <port>", result.stderr)
