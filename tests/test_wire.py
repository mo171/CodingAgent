"""The real network library against a small local server that misbehaves."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

from agent.agent import Agent
from agent.outcome import Status
from tests.helpers import AgentTestCase


def chunk(content: str | None = None, reason: str | None = None) -> bytes:
    choice = {"index": 0, "delta": {"content": content}, "finish_reason": reason}
    body = {
        "id": "1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [choice],
    }
    return b"data: " + json.dumps(body).encode() + b"\n\n"


END = b"data: [DONE]\n\n"
GOOD = (200, {}, [chunk("Done"), chunk(reason="stop"), END], False)


class WireTests(AgentTestCase):
    def serve(self, *answers) -> list[str]:
        """Each answer is (status, headers, parts of the body, break off?)."""
        left, paths = list(answers), []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["content-length"]))
                paths.append(self.path)
                status, headers, parts, breaks = left.pop(0)
                self.send_response(status)
                kind = "text/event-stream" if status == 200 else "application/json"
                for name, value in {"content-type": kind, **headers}.items():
                    self.send_header(name, value)
                # A broken stream promises more than it sends.
                length = sum(map(len, parts)) + (100 if breaks else 0)
                self.send_header("content-length", str(length))
                self.end_headers()
                for part in parts:
                    self.wfile.write(part)
                if breaks:
                    self.wfile.flush()
                    self.close_connection = True

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1"
        return paths

    async def ask(self):
        model = {"name": "m", "base_url": self.url, "api_key": "test"}
        async with Agent(self.config(model=model)) as agent:
            events = [event async for event in agent.run("hello")]
        return events[-1].data["outcome"]

    async def test_an_ordinary_answer(self):
        self.serve(GOOD)
        self.assertEqual((await self.ask()).answer, "Done")

    async def test_too_many_requests(self):
        body = [b'{"error": {"message": "slow down"}}']
        paths = self.serve((429, {"retry-after": "7"}, body, False), GOOD)
        self.assertTrue((await self.ask()).completed)
        # Only the agent tries again, not the library as well.
        self.assertEqual(len(paths), 2)
        self.pause.assert_awaited_once_with(7.0)

    async def test_a_stream_that_breaks_before_the_first_word(self):
        self.serve((200, {}, [b": waiting\n\n"], True), GOOD)
        self.assertEqual((await self.ask()).answer, "Done")

    async def test_a_stream_that_breaks_after_the_first_word(self):
        self.serve((200, {}, [chunk("Hal")], True))
        outcome = await self.ask()
        self.assertEqual(outcome.status, Status.FAILED)

    async def test_an_error_inside_the_stream(self):
        error = {"error": {"code": 502, "message": "Provider returned error"}}
        part = b"data: " + json.dumps(error).encode() + b"\n\n"
        self.serve((200, {}, [part], False), GOOD)
        self.assertEqual((await self.ask()).answer, "Done")

    async def test_a_wrong_key(self):
        body = [b'{"error": {"message": "no such key"}}']
        paths = self.serve((401, {}, body, False))
        outcome = await self.ask()
        self.assertEqual((outcome.status, len(paths)), (Status.FAILED, 1))
        self.assertIn("no such key", outcome.reason)
