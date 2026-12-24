"""A model API on this computer that sends scripted replies, for checks and tests.

    with FakeApi([[text("Hello")]]) as api:
        ...  # point base_url at api.url
        api.requests  # what was asked

It speaks the real protocol, so it fits every version of the agent.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any


def text(content: str) -> dict[str, Any]:
    return {"content": content}


def tool_fragment(
    arguments: str | None = None,
    name: str | None = None,
    id: str | None = None,
    index: int = 0,
) -> dict[str, Any]:
    call: dict[str, Any] = {"index": index, "function": {}}
    if id:
        call |= {"id": id, "type": "function"}
    if name:
        call["function"]["name"] = name
    if arguments is not None:
        call["function"]["arguments"] = arguments
    return {"tool_calls": [call]}


def tool_call(name: str, arguments: dict[str, Any], id: str = "call_1") -> dict[str, Any]:
    return tool_fragment(json.dumps(arguments), name, id)


class FakeApi:
    """Each reply is a list of pieces. The last one repeats when none is left. A number
    in place of a reply is an HTTP error, and a piece {"error": ...} one in the reply."""

    def __init__(self, replies: list[Any]):
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                api.requests.append(json.loads(body))
                reply = api.replies.pop(0) if len(api.replies) > 1 else api.replies[0]
                if isinstance(reply, int):
                    self.send_response(reply)
                    self.end_headers()
                    self.wfile.write(b'{"error": {"message": "refused by the test"}}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in api._get_chunks(reply):
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, *arguments: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/v1"

    def _get_chunks(self, pieces: list[dict[str, Any]]) -> list[dict[str, Any]]:
        def chunk(delta: dict[str, Any], reason: str | None = None) -> dict[str, Any]:
            choice = {"index": 0, "delta": delta, "finish_reason": reason}
            return head | {"choices": [choice]}

        head = {
            "id": "reply",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test/model",
        }
        calls = any("tool_calls" in piece for piece in pieces)
        usage = {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "total_tokens": 110,
            "prompt_tokens_details": {"cached_tokens": 0},
        }
        return [
            *(piece if "error" in piece else chunk(piece) for piece in pieces),
            chunk({}, "tool_calls" if calls else "stop"),
            head | {"choices": [], "usage": usage},
        ]

    def __enter__(self) -> "FakeApi":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *error: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
