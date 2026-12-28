"""A stand-in for Langfuse on this computer, for tests and for a first look.

    python -m evals.monitor.fake_server --port 8099

It is as strict as the documentation of Langfuse, and in some points stricter, so that a
mistake shows here and not after 30 minutes of a real run. It can be told to fail.
"""

from __future__ import annotations

import argparse
import base64
from collections import deque
from dataclasses import dataclass, field
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

PUBLIC, SECRET = "pk-lf-test", "sk-lf-test"
MAX_REQUEST = 5_000_000
TYPES = {
    "span", "generation", "event", "embedding", "agent", "tool", "chain", "retriever",
    "guardrail", "evaluator",
}  # fmt: skip
LEVELS = {"DEBUG", "DEFAULT", "WARNING", "ERROR"}
ON_EVERY_SPAN = ("langfuse.trace.name", "session.id", "langfuse.environment", "langfuse.observation.type")
EXPERIMENT = ("id", "name", "dataset.id", "item.id", "item.root_observation_id")
NAME = re.compile(r"[\w .()-]{1,80}")


class Bad(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Failure:
    """What the server does instead of its work, once."""

    status: int = 0
    headers: dict[str, str] = field(default_factory=dict)
    seconds: float = 0  # slow, then the normal answer
    cut_after_storing: bool = False
    cut_before: bool = False
    silent_after_storing: float = 0  # seconds until the answer
    reject: int = 0  # partial success
    path: str = ""  # only for requests that begin so


def read_attributes(attributes: Any) -> dict[str, Any]:
    if not isinstance(attributes, list):
        raise Bad("attributes is not a list")
    found: dict[str, Any] = {}
    for entry in attributes:
        if set(entry) != {"key", "value"} or len(entry["value"]) != 1:
            raise Bad(f"not a key with one value: {entry}")
        kind, value = next(iter(entry["value"].items()))
        if kind == "arrayValue":
            value = [next(iter(inner.values())) for inner in value["values"]]
        elif kind not in ("stringValue", "intValue", "doubleValue", "boolValue"):
            raise Bad(f"unknown kind of value: {kind}")
        elif kind == "stringValue" and not isinstance(value, str):
            raise Bad(f"{entry['key']} is not a string")
        if entry["key"] in found:
            raise Bad(f"{entry['key']} is there twice")
        found[entry["key"]] = value
    return found


def check_span(span: dict[str, Any]) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", str(span.get("traceId"))):
        raise Bad(f"traceId is not 32 hex digits: {span.get('traceId')}")
    for name in ("spanId", "parentSpanId"):
        value = span.get(name)
        if value is None and name == "parentSpanId":
            continue
        if not re.fullmatch(r"[0-9a-f]{16}", str(value)):
            raise Bad(f"{name} is not 16 hex digits: {value}")
    times = [span.get("startTimeUnixNano"), span.get("endTimeUnixNano")]
    if not all(isinstance(value, str) and re.fullmatch(r"\d{19}", value) for value in times):
        raise Bad(f"times must be strings of nanoseconds: {times}")
    if int(times[1]) < int(times[0]):
        raise Bad("it ends before it starts")
    if not span.get("name"):
        raise Bad("it has no name")
    found = read_attributes(span.get("attributes"))
    missing = [name for name in ON_EVERY_SPAN if name not in found]
    if missing:
        raise Bad(f"missing on a span: {missing}")
    if found["langfuse.observation.type"] not in TYPES:
        raise Bad(f"unknown type {found['langfuse.observation.type']}")
    if found.get("langfuse.observation.level", "DEFAULT") not in LEVELS:
        raise Bad("unknown level")
    for name in ("input", "output", "usage_details", "model.parameters"):
        if f"langfuse.observation.{name}" in found:
            json.loads(found[f"langfuse.observation.{name}"])
    usage = json.loads(found.get("langfuse.observation.usage_details", "{}"))
    if usage and usage["input"] + usage["input_cached_tokens"] + usage["output"] != usage["total"]:
        raise Bad(f"the parts of the usage are not the total: {usage}")
    used = [name for name in EXPERIMENT if f"langfuse.experiment.{name}" in found]
    if used and len(used) != len(EXPERIMENT):
        raise Bad(f"only a part of the experiment is there: {used}")
    return {**span, "attributes": found}


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that is killed closes its connection. That is part of the tests."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class FakeLangfuse:
    """Use it as a context manager. `plan` holds the failures, in their order."""

    def __init__(self, port: int = 0):
        self.lock = threading.RLock()
        self.spans: dict[tuple[str, str], dict[str, Any]] = {}
        self.order: list[tuple[str, str]] = []
        self.doubled: list[tuple[str, str]] = []  # arrived again
        self.bodies: list[tuple[str, bytes]] = []  # each request that was read
        self.datasets: dict[str, dict[str, Any]] = {}
        self.items: dict[str, dict[str, Any]] = {}
        self.item_writes: list[str] = []
        self.scores: dict[str, dict[str, Any]] = {}
        self.configs: dict[str, dict[str, Any]] = {}
        self.labels: list[dict[str, Any]] = []
        self.refused: list[str] = []
        self.plan: deque[Failure] = deque()
        self.down: Failure | None = None  # as long as it is set
        handler = type("Handler", (_Handler,), {"fake": self})
        self._server = _Server(("127.0.0.1", port), handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> FakeLangfuse:
        run = {"poll_interval": 0.02}
        threading.Thread(target=self._server.serve_forever, kwargs=run, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    def next_failure(self, path: str) -> Failure | None:
        with self.lock:
            if self.down:
                return self.down
            if self.plan and path.startswith(self.plan[0].path):
                return self.plan.popleft()
        return None

    # ── The endpoints ─────────────────────────────────────

    def answer(self, method: str, path: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
        with self.lock:
            if (method, path) == ("POST", "/api/public/otel/v1/traces"):
                return self._take_spans(body)
            if (method, path) == ("POST", "/api/public/scores"):
                return self._take_scores(body)
            if path == "/api/public/score-configs":
                if method == "POST":
                    return 200, self._create_config(body)
                return 200, _page(list(self.configs.values()), query)
            if path == "/api/public/v2/datasets":
                if method == "POST":
                    return 200, self._create_dataset(body)
                return 200, _page(list(self.datasets.values()), query)
            if path == "/api/public/dataset-items":
                if method == "POST":
                    return 200, self._write_item(body)
                name = query.get("datasetName")
                items = [i for i in self.items.values() if name in (None, i["datasetName"])]
                return 200, _page(items, query)
            if (method, path) == ("GET", "/api/public/v2/observations"):
                return 200, self._list_spans(query)
            if (method, path) == ("GET", "/api/public/projects"):
                project = {"id": "p1", "name": "evals of the test", "metadata": {}}
                return 200, {"data": [project | {"organization": {"id": "o", "name": "o"}}]}
            if (method, path) == ("GET", "/api/public/v3/scores"):
                return 200, self._list_labels(query)
        raise Bad(f"{method} {path} does not exist", 404)

    def _take_spans(self, body: Any) -> tuple[int, Any]:
        spans = [
            check_span(span)
            for resource in body["resourceSpans"]
            for scope in resource["scopeSpans"]
            for span in scope["spans"]
        ]
        for span in spans:
            key = (span["traceId"], span["spanId"])
            if key in self.spans:
                # The real one shows it twice if some time has passed.
                self.doubled.append(key)
                if self.spans[key] != span:
                    raise Bad(f"the span {key} came again with another content")
            else:
                self.order.append(key)
            self.spans[key] = span
        return 200, {}

    def _take_scores(self, body: Any) -> tuple[int, Any]:
        if not isinstance(body, list):
            raise Bad("scores are sent as a list")
        errors = []
        for score in body:
            problem = self._check_score(score)
            if problem:
                errors.append({"message": problem})
                continue
            old = self.scores.get(score["id"])
            if old and (old["name"], old["timestamp"]) != (score["name"], score["timestamp"]):
                raise Bad("to replace a score its name and timestamp must be the same")
            self.scores[score["id"]] = score
        if errors:
            return 207, {"accepted": len(body) - len(errors), "rejected": len(errors), "errors": errors}
        return 202, {"message": "Accepted"}

    def _check_score(self, score: dict[str, Any]) -> str:
        if not (score.get("traceId") or score.get("sessionId")):
            return "a score belongs to a trace or a session"
        kind, value = score.get("dataType", "NUMERIC"), score["value"]
        if kind == "BOOLEAN" and value not in (0, 1):
            return "a boolean is 0 or 1"
        if kind == "CATEGORICAL" and not isinstance(value, str):
            return "a category is a text"
        if kind == "NUMERIC" and (isinstance(value, (bool, str))):
            return "not a number"
        config = self.configs.get(score.get("configId") or "")
        if score.get("configId") and config is None:
            return "unknown config"
        if config and config.get("categories") and kind == "CATEGORICAL":
            if value not in [category["label"] for category in config["categories"]]:
                return f"{value} is no category of {config['name']}"
        return ""

    def _create_config(self, body: dict[str, Any]) -> dict[str, Any]:
        if not NAME.fullmatch(body["name"]):
            raise Bad(f"not allowed as a name: {body['name']}")
        if body["dataType"] == "BOOLEAN" and "categories" in body:
            raise Bad("categories of a boolean cannot be passed")
        config = {"id": f"config-{len(self.configs)}", "isArchived": False, **body}
        self.configs[config["id"]] = config
        return config

    def _create_dataset(self, body: dict[str, Any]) -> dict[str, Any]:
        old = self.datasets.get(body["name"])
        dataset = {"id": old["id"] if old else f"dataset-{len(self.datasets)}", **body}
        self.datasets[body["name"]] = dataset
        return dataset

    def _write_item(self, body: dict[str, Any]) -> dict[str, Any]:
        if body["datasetName"] not in self.datasets:
            raise Bad("no such dataset", 404)
        old = self.items.get(body["id"])
        if len(body["id"]) > 255 or (old and old["datasetName"] != body["datasetName"]):
            raise Bad("the id is too long or used in another dataset")
        self.item_writes.append(body["id"])
        self.items[body["id"]] = {**body, "status": body.get("status") or "ACTIVE"}
        return self.items[body["id"]]

    def _list_spans(self, query: dict[str, str]) -> dict[str, Any]:
        found = [{"id": id, "traceId": t} for t, id in self.spans if t == query["traceId"]]
        start, limit = int(query.get("cursor", 0)), min(int(query.get("limit", 50)), 10)
        meta = {"cursor": str(start + limit)} if start + limit < len(found) else {}
        return {"data": found[start : start + limit], "meta": meta}

    def _list_labels(self, query: dict[str, str]) -> dict[str, Any]:
        source = query.get("source")
        labels = [label for label in self.labels if source in (None, label["source"])]
        start, limit = int(query.get("cursor", 0)), min(int(query.get("limit", 50)), 2)
        meta: dict[str, Any] = {"limit": limit}
        if start + limit < len(labels):
            meta["cursor"] = str(start + limit)
        return {"data": labels[start : start + limit], "meta": meta}

    # ── To look at ────────────────────────────────────────

    def show(self) -> str:
        """All traces as a tree of plain text."""
        with self.lock:
            spans = list(self.spans.values())
            scores = list(self.scores.values())
        lines = []
        for trace in dict.fromkeys(span["traceId"] for span in spans):
            own = [span for span in spans if span["traceId"] == trace]
            lines.append(f"trace {own[0]['attributes']['langfuse.trace.name']} ({trace[:8]})")
            ids = {span["spanId"] for span in own}
            tops = [span for span in own if span.get("parentSpanId") not in ids]
            for span in _sort(tops):
                self._show_span(span, own, 1, lines)
            found = [f"{s['name']}={s['value']}" for s in scores if s.get("traceId") == trace]
            if found:
                lines.append(f"  scores: {', '.join(found)}")
        alone = {s["traceId"] for s in scores} - {span["traceId"] for span in spans}
        lines += [f"scores without steps ({trace[:8]})" for trace in sorted(alone)]
        return "\n".join(lines)

    def _show_span(self, span: dict[str, Any], own: list[Any], depth: int, lines: list[str]) -> None:
        found = span["attributes"]
        seconds = (int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1e9
        level = found.get("langfuse.observation.level", "DEFAULT")
        # A parent comes when it has ended.
        missing = depth == 1 and span.get("parentSpanId")
        lines.append(
            f"{'  ' * depth}{found['langfuse.observation.type']} {span['name']} {seconds:.1f}s"
            f"{'' if level == 'DEFAULT' else f' {level}'}{' (its parent still works)' if missing else ''}"
        )
        for child in _sort([s for s in own if s.get("parentSpanId") == span["spanId"]]):
            self._show_span(child, own, depth + 1, lines)


def _sort(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(spans, key=lambda span: int(span["startTimeUnixNano"]))


def _page(entries: list[Any], query: dict[str, str]) -> dict[str, Any]:
    page, limit = int(query.get("page", 1)), int(query.get("limit", 50))
    if limit > 100:
        raise Bad("at most 100 on a page")
    pages = -(-len(entries) // limit)
    meta = {"page": page, "limit": limit, "totalItems": len(entries), "totalPages": pages}
    return {"data": entries[(page - 1) * limit : page * limit], "meta": meta}


class _Handler(BaseHTTPRequestHandler):
    fake: FakeLangfuse
    protocol_version = "HTTP/1.1"

    def log_message(self, *_: Any) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/tree":
            return self._reply(200, self.fake.show().encode("utf-8"), "text/plain; charset=utf-8")
        self._work("GET", b"")

    def do_POST(self) -> None:
        self._work("POST", self.rfile.read(int(self.headers.get("content-length") or 0)))

    def _work(self, method: str, raw: bytes) -> None:
        url = urlsplit(self.path)
        with self.fake.lock:
            self.fake.bodies.append((url.path, raw))
        failure = self.fake.next_failure(url.path) or Failure()
        if failure.cut_before:
            return self._cut()
        time.sleep(failure.seconds)
        if failure.status:
            return self._reply(failure.status, b'{"message": "as told"}', headers=failure.headers)
        try:
            status, answer = self._answer(method, url.path, url.query, raw)
        except Bad as error:
            with self.fake.lock:
                self.fake.refused.append(str(error))
            status, answer = error.status, {"message": str(error)}
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            with self.fake.lock:
                self.fake.refused.append(repr(error))
            status, answer = 400, {"message": repr(error)}
        if failure.cut_after_storing:
            return self._cut()
        time.sleep(failure.silent_after_storing)
        if failure.reject and status == 200:
            answer = {"partialSuccess": {"rejectedSpans": str(failure.reject), "errorMessage": "as told"}}
        self._reply(status, json.dumps(answer).encode("utf-8"))

    def _answer(self, method: str, path: str, query: str, raw: bytes) -> tuple[int, Any]:
        expected = "Basic " + base64.b64encode(f"{PUBLIC}:{SECRET}".encode()).decode()
        if self.headers.get("authorization") != expected:
            raise Bad("Invalid credentials", 401)
        if len(raw) > MAX_REQUEST:
            raise Bad("too large", 413)
        if self.headers.get("content-encoding") == "gzip":
            if not path.endswith("/otel/v1/traces"):
                raise Bad("Invalid JSON")  # what the real one says: it unpacks only traces
            raw = gzip.decompress(raw)
        if path.endswith("/otel/v1/traces") and self.headers.get("x-langfuse-ingestion-version") != "4":
            raise Bad("without the version header it would arrive 10 minutes later")
        params = {name: values[-1] for name, values in parse_qs(query).items()}
        return self.fake.answer(method, path, params, json.loads(raw) if raw else None)

    def _cut(self) -> None:
        self.close_connection = True
        self.connection.close()

    def _reply(
        self, status: int, body: bytes, kind: str = "application/json", headers: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        for name, value in ({"Content-Type": kind} | (headers or {})).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8099)
    port = parser.parse_args().port
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    with FakeLangfuse(port) as fake:
        print(
            f"Listening. Use it with\nLANGFUSE_BASE_URL={fake.url}\nLANGFUSE_PUBLIC_KEY={PUBLIC}\n"
            f"LANGFUSE_SECRET_KEY={SECRET}\n",
            flush=True,
        )
        shown = ""
        try:
            while True:
                time.sleep(1)
                if (tree := fake.show()) != shown:
                    shown = tree
                    print(f"── {time.strftime('%H:%M:%S')} ──\n{tree}\n", flush=True)
                while fake.refused:
                    print(f"REFUSED: {fake.refused.pop(0)}", flush=True)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
