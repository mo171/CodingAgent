"""The way of every agent under test to the model.

    with Gateway(upstream, key, model) as gateway:
        token = gateway.open_trial("run-1/task-1", folder / "gateway.jsonl")
        ...  # the agent uses http://<relay>:8080/<token>/v1 with any key
        usage = gateway.close_trial(token)

It holds the real key, passes requests on to one endpoint and one model, waits when the
endpoint is busy, and writes down every call. No agent has to know about it, so all of
them are measured alike.

Everything happens in one event loop in a thread of its own. So nothing here needs a
lock, and a client that hangs up can end a call that waits for the model in silence.
One connection serves one request.
"""

import asyncio
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import ipaddress
import json
import logging
from pathlib import Path
import random
import re
import secrets
import threading
import time
import traceback
from typing import Any, Awaitable, Callable, Coroutine

import h11
import httpx

logger = logging.getLogger(__name__)

# A little more than a minute, because not all requests travel equally fast.
WINDOW = 60.5
PAUSE = (8.0, 15.0)
RETRIED = {429, 502, 503, 504}
GRACE = 5.0  # for calls that still run when their trial is closed
# A container must not fill the memory of the host. A trial is one agent with a few
# sub-agents, and the longest context of a model is a few million characters.
MAX_BODY = 16_000_000
MAX_CALLS = 16  # of one trial at the same time
MAX_CONNECTIONS = 256
HEAD_SEC = 15.0
BODY_SEC = 60.0
LINGER_SEC = 1.0
# Fields of OpenRouter and OpenAI that cost money even with a free model, lead to the
# web, or bring settings that nobody can see here.
REFUSED_FIELDS = ("plugins", "preset", "web_search", "web_search_options")
MAX_ERROR = 1000
# The model may think for a long time before it says anything.
TIMEOUT = httpx.Timeout(connect=30, read=600, write=60, pool=None)


@dataclass
class Usage:
    """What a trial has used. A call counts when it has ended, waiting at once."""

    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    # Seconds in which at least one call waited for the limit or for a busy endpoint.
    # Not the sum over the calls: two sub-agents that wait together lose the time once.
    waited: float = 0.0
    without_usage: int = 0  # calls that may have used tokens, and nobody knows how many
    errors: dict[str, int] = field(default_factory=dict)
    # Of the call that ended last, so None again after a success.
    last_error_kind: str | None = None
    last_error: str | None = None


class _ClientGone(Exception):
    pass


@dataclass
class _Failure:
    """An attempt that gave the client nothing yet."""

    status: int
    body: bytes
    code: int | None  # what decides: the status, or the code in the body of a 200
    text: str
    content_type: str = "application/json"
    retry_after: str | None = None
    retried: bool = False
    may_have_used: bool = False  # the model may have worked although no reply came


class _Secret:
    def __init__(self, key: str):
        self.key = key.strip()
        if not (self.key.isascii() and self.key.isprintable()):
            raise ValueError("The key has characters that no key has.")
        forms = {self.key, json.dumps(self.key)[1:-1], self.key.replace("/", "\\/")}
        self._forms = sorted(forms - {""}, key=len, reverse=True)

    def hide(self, text: str) -> str:
        for form in self._forms:
            text = text.replace(form, "***")
        return text

    def hide_bytes(self, data: bytes) -> bytes:
        for form in self._forms:
            data = data.replace(form.encode(), b"***")
        return data

    def hide_in(self, value: Any) -> Any:
        return json.loads(self.hide(json.dumps(value)))


class _Limit:
    """At most so many requests in any minute, first come first served."""

    def __init__(self, per_minute: int, clock: Callable[[], float], sleep: Callable[..., Awaitable]):
        self._per_minute = per_minute
        self._clock = clock
        self._sleep = sleep
        self._starts: deque[float] = deque()
        self._turn = asyncio.Lock()  # lets them in in the order of arrival

    async def wait(self) -> None:
        async with self._turn:
            while True:
                now = self._clock()
                while self._starts and now - self._starts[0] >= WINDOW:
                    self._starts.popleft()
                if len(self._starts) < self._per_minute:
                    self._starts.append(now)
                    return
                await self._sleep(self._starts[0] + WINDOW - now)


class _Reply:
    """Puts the pieces of a reply together for the record."""

    def __init__(self) -> None:
        self.finish_reason: str | None = None
        self.usage: dict[str, int] | None = None
        self._text: list[str] = []
        self._reasoning: list[str] = []
        self._calls: list[dict[str, Any]] = []
        self._current: dict[Any, dict[str, Any]] = {}

    def add(self, chunk: dict[str, Any]) -> None:
        if chunk.get("usage"):
            self.usage = _read_usage(chunk["usage"])
        for choice in chunk.get("choices") or []:
            if choice.get("index"):
                continue  # Nobody asks for several replies.
            self.finish_reason = choice.get("finish_reason") or self.finish_reason
            delta = choice.get("delta") or {}
            self._text.append(_text(delta.get("content")))
            # Some providers send the same text under both names.
            self._reasoning.append(
                _text(delta.get("reasoning_content")) or _text(delta.get("reasoning"))
            )
            for part in delta.get("tool_calls") or []:
                self._add_call(part)

    def add_whole(self, body: dict[str, Any]) -> None:
        """A reply that was not streamed is a stream of one piece."""
        choices = []
        for choice in body.get("choices") or []:
            message = dict(choice.get("message") or {})
            calls = message.get("tool_calls") or []
            message["tool_calls"] = [{**call, "index": i} for i, call in enumerate(calls)]
            choices.append({**choice, "delta": message})
        self.add({**body, "choices": choices})

    def _add_call(self, part: dict[str, Any]) -> None:
        function = part.get("function") or {}
        id, name = _text(part.get("id")), _text(function.get("name"))
        call = self._current.get(part.get("index"))
        # Some providers leave out the index, or send 0 for every call. Then a new id
        # together with a name starts a new call.
        if call is None or (call["name"] and name and id and id != call["id"]):
            call = {"id": id, "name": "", "arguments": ""}
            self._calls.append(call)
            self._current[part.get("index")] = call
        call["name"] = call["name"] or name
        arguments = function.get("arguments")
        if arguments and not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        call["arguments"] += arguments or ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": "".join(self._text),
            "reasoning": "".join(self._reasoning),
            "calls": self._calls,
            "finish_reason": self.finish_reason,
        }


class _Stream:
    """Reads the events of a stream while they pass, in whole lines: only these can be
    checked for the key, and a client can do nothing with less."""

    def __init__(self, reply: _Reply, hides_usage: bool):
        self.has_data = False
        self.done = False
        self.unread = 0
        self.error: Any = None
        self.starts_with_error = False
        self._reply = reply
        self._hides_usage = hides_usage
        self._rest = b""
        self._drops_blank = False

    def read(self, piece: bytes) -> bytes:
        """What of it the client may see now."""
        self._rest += piece
        end = self._rest.rfind(b"\n") + 1
        lines, self._rest = self._rest[:end], self._rest[end:]
        return b"".join(self._read_line(line) for line in lines.splitlines(keepends=True))

    def end(self) -> bytes:
        rest, self._rest = self._rest, b""
        return self._read_line(rest) if rest else b""

    def _read_line(self, line: bytes) -> bytes:
        drops_blank, self._drops_blank = self._drops_blank, False
        if drops_blank and not line.strip():
            return b""
        if not line.startswith(b"data:"):
            return line
        is_first, self.has_data = not self.has_data, True
        data = line[5:].strip()
        if data == b"[DONE]":
            self.done = True
            return line
        try:
            chunk = json.loads(data.decode("utf-8", "replace"))
            if chunk.get("error"):
                self.error = chunk["error"]
                self.starts_with_error = is_first
                return line
            self._reply.add(chunk)
        except (ValueError, TypeError, AttributeError, RecursionError):
            self.unread += 1
            return line
        if self._hides_usage and chunk.get("usage") and not chunk.get("choices"):
            self._drops_blank = True
            return b""
        return line


class _Client:
    """The connection to the agent. It carries one request and one answer."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, secret: _Secret
    ):
        self.status: int | None = None  # what the client got
        self._reader = reader
        self._writer = writer
        self._secret = secret
        self._http = h11.Connection(h11.SERVER)

    async def read_head(self) -> tuple[str, str] | None:
        """Method and path. None if the connection was closed without a request."""
        while (event := self._http.next_event()) is h11.NEED_DATA:
            await self._receive()
        if not isinstance(event, h11.Request):
            return None
        target = event.target.decode("ascii", "replace")
        return event.method.decode(), target.partition("?")[0]

    async def read_body(self) -> bytes | None:
        """None if it is too large."""
        body: list[bytes] = []
        size = 0
        while True:
            event = self._http.next_event()
            if event is h11.NEED_DATA:
                if self._http.they_are_waiting_for_100_continue:
                    await self._write(h11.InformationalResponse(status_code=100, headers=[]))
                await self._receive()
            elif isinstance(event, h11.Data):
                size += len(event.data)
                if size > MAX_BODY:
                    return None
                body.append(bytes(event.data))
            else:
                return b"".join(body)

    async def _receive(self) -> None:
        try:
            self._http.receive_data(await self._reader.read(65536))
        except OSError as e:
            raise _ClientGone() from e

    async def wait_until_gone(self) -> None:
        try:
            while await self._reader.read(65536):
                pass  # There is no second request on a connection.
        except OSError:
            pass

    async def linger(self) -> None:
        """Throws away what a refused client still sends, for a moment. If the connection
        were closed at once, the client would often lose the refusal."""
        if self.status is None or self._http.their_state is not h11.SEND_BODY:
            return
        try:
            self._writer.write_eof()
            await asyncio.wait_for(self.wait_until_gone(), LINGER_SEC)
        except (asyncio.TimeoutError, OSError):
            pass

    async def start(self, status: int, headers: dict[str, str]) -> None:
        fields = [(name, self._secret.hide(value)) for name, value in headers.items()]
        fields.append(("Connection", "close"))
        await self._write(h11.Response(status_code=status, headers=fields))
        self.status = status

    async def send(self, data: bytes) -> None:
        if data:
            await self._write(h11.Data(data=self._secret.hide_bytes(data)))

    async def finish(self) -> None:
        await self._write(h11.EndOfMessage())

    async def reply(
        self, status: int, body: bytes, content_type: str = "application/json", **more: str
    ) -> None:
        body = self._secret.hide_bytes(body)
        headers = {"Content-Type": content_type, "Content-Length": str(len(body)), **more}
        await self.start(status, headers)
        await self.send(body)
        await self.finish()

    async def refuse(self, status: int, message: str) -> None:
        await self.reply(status, _error_body(status, message))

    def close(self) -> None:
        self._writer.close()

    def abort(self) -> None:
        self._writer.transport.abort()

    async def _write(self, event: Any) -> None:
        data = self._http.send(event)
        try:
            self._writer.write(data or b"")
            await self._writer.drain()
        except OSError as e:
            raise _ClientGone() from e


class _Call:
    """One request of a client, from its arrival to its line in the record."""

    def __init__(self, trial: "_Trial", client: _Client):
        self.trial = trial
        self.client = client
        self.id = trial.get_next_id()
        self.body: dict[str, Any] = {}
        self.started = _now()
        self.first_piece: str | None = None
        self.reply = _Reply()
        self.complete = False  # the client got all there is
        self.error: str | None = None
        self.error_kind: str | None = None
        self.attempts = 0
        self.waited = 0.0
        self.may_have_used = False

    def fail(self, kind: str, text: str) -> None:
        self.error_kind = kind
        self.error = text

    async def wait(self, waiting: Awaitable[None]) -> None:
        started = self.trial.start_waiting()
        try:
            await waiting
        finally:
            self.waited += self.trial.stop_waiting() - started


class _Trial:
    def __init__(self, name: str, file: Path, clock: Callable[[], float], secret: _Secret):
        file.parent.mkdir(parents=True, exist_ok=True)
        if file.exists() and file.stat().st_size:
            raise FileExistsError(f"{file} has the records of another trial.")
        self.name = name
        self.running: dict[asyncio.Task, _Client] = {}
        self.problem: str | None = None
        self._file = file.open("ab")
        self._clock = clock
        self._secret = secret
        self._usage = Usage()
        self._known: set[str] = set()
        self._last_id = 0
        self._waiting = 0
        self._waiting_since = 0.0

    def get_next_id(self) -> int:
        self._last_id += 1
        return self._last_id

    def start_waiting(self) -> float:
        now = self._clock()
        if not self._waiting:
            self._waiting_since = now
        self._waiting += 1
        return now

    def stop_waiting(self) -> float:
        now = self._clock()
        self._waiting -= 1
        if not self._waiting:
            self._usage.waited += now - self._waiting_since
        return now

    def get_usage(self) -> Usage:
        going_on = self._clock() - self._waiting_since if self._waiting else 0.0
        return replace(
            self._usage, waited=self._usage.waited + going_on, errors=dict(self._usage.errors)
        )

    def save(self, call: _Call) -> None:
        """Counts the call and writes its line, after the messages that it needs."""
        try:
            self._count(call)
            lines, new = self._describe(call)
            # In one piece, so that somebody who reads along sees whole lines. Only
            # ASCII, because half a character from a model does not fit into UTF-8.
            self._file.write("".join(json.dumps(line) + "\n" for line in lines).encode("ascii"))
            self._file.flush()
            self._known |= new
        except Exception as e:
            self.problem = self._secret.hide(f"{type(e).__name__}: {e}")
            logger.error("Call %s of %s is not in the record: %s", call.id, self.name, self.problem)

    def _count(self, call: _Call) -> None:
        total, used = self._usage, call.reply.usage
        total.requests += 1
        if used:
            total.prompt_tokens += used["prompt_tokens"]
            total.completion_tokens += used["completion_tokens"]
            total.cached_tokens += used["cached_tokens"]
        elif call.may_have_used:
            total.without_usage += 1
        total.last_error_kind = call.error_kind
        total.last_error = self._get_error(call) if call.error_kind else None
        if call.error_kind:
            total.errors[call.error_kind] = total.errors.get(call.error_kind, 0) + 1

    def _get_error(self, call: _Call) -> str | None:
        # Hidden before it is cut: half a key would not be found.
        return self._secret.hide(call.error)[:MAX_ERROR] if call.error else None

    def _describe(self, call: _Call) -> tuple[list[dict[str, Any]], set[str]]:
        body = self._secret.hide_in(call.body)
        messages = body.pop("messages", None)
        messages = messages if isinstance(messages, list) else []
        tools = body.pop("tools", None)
        model = body.pop("model", None)
        lines: list[dict[str, Any]] = []
        new: set[str] = set()

        def refer(kind: str, value: Any) -> str:
            hash = _hash(value)
            if hash not in self._known | new:
                new.add(hash)
                lines.append({"kind": kind, "hash": hash, kind: value})
            return hash

        hashes = [refer("message", message) for message in messages]
        tools_hash = refer("tools", tools) if tools else None
        lines.append(
            {
                "kind": "call",
                "id": call.id,
                "trial": self.name,
                "conversation": _hash(_get_opening(messages)),
                "started": call.started,
                "first_piece": call.first_piece,
                "ended": _now(),
                "model": _text(model),
                "messages": hashes,
                "tools": tools_hash,
                "options": body,
                "status": call.client.status,
                "reply": self._secret.hide_in(call.reply.as_dict()),
                "usage": call.reply.usage,
                "error": self._get_error(call),
                "error_kind": call.error_kind,
                "attempts": call.attempts,
                "waited": round(call.waited, 3),
            }
        )
        return lines, new

    def close(self) -> None:
        self._file.close()


class Gateway:
    def __init__(
        self,
        upstream: str,
        key: str,
        model: str,
        per_minute: int = 40,
        patience: float = 300,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        address: str = "127.0.0.1",
    ):
        if httpx.URL(upstream).scheme not in {"http", "https"}:
            raise ValueError("The upstream needs an address with http or https.")
        if ipaddress.ip_address(address).is_unspecified:
            raise ValueError("The gateway holds a key, so it never listens on all addresses.")
        if per_minute < 1:
            raise ValueError("At least one request a minute is needed.")
        self.port = 0
        self._address = address
        self._url = f"{upstream.rstrip('/')}/chat/completions"
        self._secret = _Secret(key)
        self._model = model
        self._patience = patience
        self._clock = clock
        self._sleep = sleep
        self._limit = _Limit(per_minute, clock, sleep)
        self._refuses_usage_option = False
        self._trials: dict[str, _Trial] = {}
        self._connections: dict[asyncio.Task, _Client] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    # Called from the threads of the runner

    def __enter__(self) -> "Gateway":
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="gateway", daemon=True)
        self._thread.start()
        try:
            self._run(self._start())
        except BaseException:
            self._end_loop()
            raise
        return self

    def __exit__(self, *error: Any) -> None:
        try:
            self._run(self._stop())
        finally:
            self._end_loop()

    def open_trial(self, trial: str, file: Path) -> str:
        return self._run(self._open_trial(trial, Path(file)))

    def usage(self, token: str) -> Usage:
        """The numbers of an open trial at this moment."""
        return self._run(self._get_usage(token))

    def close_trial(self, token: str, grace: float = GRACE) -> Usage:
        """No new call from now on. Those that still run get a little time to end."""
        trial = self._run(self._close_trial(token, grace))
        if trial.problem:
            raise RuntimeError(f"The records of {trial.name} are not complete: {trial.problem}")
        return trial.get_usage()

    def _run(self, work: Coroutine[Any, Any, Any]) -> Any:
        if self._loop is None:
            work.close()
            raise RuntimeError("The gateway does not run.")
        return asyncio.run_coroutine_threadsafe(work, self._loop).result()

    def _end_loop(self) -> None:
        loop, self._loop = self._loop, None
        loop.call_soon_threadsafe(loop.stop)
        self._thread.join()
        loop.close()

    # Everything below runs in the event loop

    async def _start(self) -> None:
        # A new connection for every attempt. An old one may just be closing, and that
        # would look like an outage and cost a pause.
        limits = httpx.Limits(max_connections=None, max_keepalive_connections=0)
        self._http = httpx.AsyncClient(timeout=TIMEOUT, limits=limits, follow_redirects=False)
        self._server = await asyncio.start_server(self._serve, self._address, 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _stop(self) -> None:
        self._server.close()
        for token in list(self._trials):
            await self._close_trial(token, 0)
        for client in self._connections.values():
            client.abort()
        if self._connections:
            await asyncio.wait(list(self._connections), timeout=10)
        await self._http.aclose()
        await asyncio.get_running_loop().shutdown_default_executor()

    async def _open_trial(self, name: str, file: Path) -> str:
        token = secrets.token_urlsafe(24)
        self._trials[token] = _Trial(name, file, self._clock, self._secret)
        return token

    async def _get_usage(self, token: str) -> Usage:
        if token not in self._trials:
            raise ValueError("There is no open trial with this token.")
        return self._trials[token].get_usage()

    async def _close_trial(self, token: str, grace: float) -> _Trial:
        trial = self._trials.pop(token, None)
        if trial is None:
            raise ValueError("There is no open trial with this token.")
        if trial.running:
            await asyncio.wait(list(trial.running), timeout=grace)
        for client in trial.running.values():
            client.abort()
        if trial.running:
            await asyncio.wait(list(trial.running), timeout=10)
        if trial.running:
            trial.problem = f"{len(trial.running)} calls did not end."
        trial.close()
        return trial

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client = _Client(reader, writer, self._secret)
        if len(self._connections) >= MAX_CONNECTIONS:
            logger.warning("More than %s connections: a new one was closed.", MAX_CONNECTIONS)
            client.abort()
            return
        task = asyncio.current_task()
        self._connections[task] = client
        try:
            head = await asyncio.wait_for(client.read_head(), HEAD_SEC)
            if head:
                await self._route(client, *head)
                await client.linger()
        except (_ClientGone, asyncio.TimeoutError, OSError, h11.ProtocolError) as e:
            logger.info("A connection ended early: %s", type(e).__name__)
        except Exception:
            logger.error("The gateway failed: %s", self._secret.hide(traceback.format_exc()))
        finally:
            client.close()
            del self._connections[task]

    async def _route(self, client: _Client, method: str, path: str) -> None:
        """Decides from the headers alone. Only a call of an open trial is read further."""
        parts = re.fullmatch(r"/([^/]+)(/.*)", path)
        trial = self._trials.get(parts[1]) if parts else None
        if trial is None:
            await client.refuse(403, "This token belongs to no open trial.")
        elif method == "POST":
            await self._serve_call(trial, client, parts[2])
        elif (method, parts[2]) == ("GET", "/v1/models"):
            model = {"id": self._model, "object": "model", "created": 0, "owned_by": "gateway"}
            await client.reply(200, json.dumps({"object": "list", "data": [model]}).encode())
        else:
            await client.refuse(404, f"The gateway does not offer {method} {parts[2]}.")

    async def _serve_call(self, trial: _Trial, client: _Client, path: str) -> None:
        """Whatever happens in here, the call gets its one line."""
        task = asyncio.current_task()
        is_one_too_many = len(trial.running) >= MAX_CALLS
        trial.running[task] = client
        call = _Call(trial, client)
        try:
            if is_one_too_many:
                refusal = 429, f"More than {MAX_CALLS} calls of one trial at the same time."
            else:
                refusal = await self._read_call(call, path)
            if refusal:
                call.fail("request", refusal[1])
                await client.refuse(*refusal)
            else:
                await self._answer_until_gone(call)
        except (_ClientGone, h11.RemoteProtocolError):
            pass
        except Exception as e:
            logger.error("Call %s failed: %s", call.id, self._secret.hide(traceback.format_exc()))
            call.fail("outage", f"The gateway failed: {type(e).__name__}: {e}")
            if client.status is None:
                await client.refuse(500, call.error)
        finally:
            if not call.complete and not call.error_kind:
                call.fail("client_gone", "The client hung up.")
            trial.save(call)
            del trial.running[task]

    async def _read_call(self, call: _Call, path: str) -> tuple[int, str] | None:
        """Reads the request. Returns status and reason if it goes no further."""
        if path != "/v1/chat/completions":
            return 404, f"The gateway does not offer POST {path}."
        try:
            data = await asyncio.wait_for(call.client.read_body(), BODY_SEC)
        except asyncio.TimeoutError:
            return 408, f"The request did not arrive within {BODY_SEC:g} seconds."
        if data is None:
            return 413, f"The request has more than {MAX_BODY} bytes."
        try:
            body = json.loads(data)
            json.dumps(body)
        except (ValueError, RecursionError):
            return 400, "The request is not valid JSON."
        if not isinstance(body, dict):
            return 400, "The request has to be a JSON object."
        call.body = body
        reason = self._find_forbidden(body)
        return (400, reason) if reason else None

    def _find_forbidden(self, body: dict[str, Any]) -> str | None:
        if not isinstance(body.get("messages"), list):
            return "The request has no list of messages."
        # `models` names others that OpenRouter may use instead.
        for model in [body.get("model"), *_as_list(body.get("models"))]:
            if model != self._model:
                return f"Only the model {self._model} may be used here, not {model}."
        for name in REFUSED_FIELDS:
            # An empty one can switch something on, so only null is the same as none.
            if body.get(name) is not None:
                return f"The field {name} may not be used here."
        for tool in _as_list(body.get("tools")):
            kind = tool.get("type") if isinstance(tool, dict) else None
            if kind != "function":
                return f"Only tools of the type function may be used here, not {kind}."
        return None

    async def _answer_until_gone(self, call: _Call) -> None:
        work = asyncio.create_task(self._answer(call))
        gone = asyncio.create_task(call.client.wait_until_gone())
        try:
            await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            work.cancel()
            gone.cancel()
            await asyncio.gather(work, gone, return_exceptions=True)
        if not work.cancelled():
            work.result()  # raises what went wrong in it

    async def _answer(self, call: _Call) -> None:
        """Tries until there is an answer, or an error that waiting does not end."""
        adds_usage = self._can_add_usage(call.body)
        patience_ends: float | None = None
        while True:
            await call.wait(self._limit.wait())
            call.attempts += 1
            call.may_have_used = True
            failure = await self._try(call, adds_usage)
            if failure is None:
                return
            call.may_have_used = failure.may_have_used
            if adds_usage and failure.code in {400, 422}:
                # What the gateway added must never be the reason for an error.
                adds_usage = False
                if "stream_options" in failure.text or "include_usage" in failure.text:
                    self._refuses_usage_option = True
                continue
            if not failure.retried:
                break
            now = self._clock()
            if patience_ends is None:
                patience_ends = now + self._patience
            left = patience_ends - now
            if left < 1:
                break
            pause = max(random.uniform(*PAUSE), _read_retry_after(failure.retry_after))
            await call.wait(self._sleep(min(pause, left)))
        call.fail(_get_kind(failure.code), failure.text)
        more = {"Retry-After": failure.retry_after} if failure.retry_after else {}
        await call.client.reply(failure.status, failure.body, failure.content_type, **more)

    def _can_add_usage(self, body: dict[str, Any]) -> bool:
        options = body.get("stream_options") or {}
        return (
            bool(body.get("stream"))
            and isinstance(options, dict)
            and not options.get("include_usage")
            and not self._refuses_usage_option
        )

    async def _try(self, call: _Call, adds_usage: bool) -> _Failure | None:
        """One request to the endpoint. None if the client got its answer from it, as far
        as there was one."""
        body = call.body
        if adds_usage:
            options = {**(body.get("stream_options") or {}), "include_usage": True}
            body = {**body, "stream_options": options}
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if self._secret.key:
            headers["Authorization"] = f"Bearer {self._secret.key}"
        # Always written anew: what was checked is what is sent.
        content = json.dumps(body).encode("ascii")
        call.reply = _Reply()
        try:
            async with self._http.stream(
                "POST", self._url, content=content, headers=headers
            ) as response:
                kind = response.headers.get("Content-Type", "")
                if response.is_success and body.get("stream") and "json" not in kind:
                    return await self._pass_stream(call, response, adds_usage)
                return await self._pass_whole(call, response)
        except httpx.HTTPError as e:
            text = f"{type(e).__name__}: {e}"
            if call.client.status is None:
                unreached = isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
                return _Failure(
                    502, _error_body(502, text), None, text, retried=True, may_have_used=not unreached
                )
            if call.complete:
                await call.client.finish()
            else:
                # The connection is closed without an end, as the endpoint did it.
                call.fail("broken_stream", text)
            return None

    async def _pass_whole(self, call: _Call, response: httpx.Response) -> _Failure | None:
        data = await response.aread()
        text = data.decode("utf-8", "replace")
        code: int | None = response.status_code
        if response.is_success:
            try:
                body = json.loads(text)
            except (ValueError, RecursionError):
                body = None
            if isinstance(body, dict) and body.get("choices"):
                call.first_piece = _now()
                call.reply.add_whole(body)
                await call.client.reply(response.status_code, data, _get_type(response))
                call.complete = True
                return None
            # A 200 that holds an error, or nothing that is a reply.
            error = body.get("error") if isinstance(body, dict) else None
            code = _get_code(error)
        return self._get_failure(response, data, code, text)

    async def _pass_stream(
        self, call: _Call, response: httpx.Response, hides_usage: bool
    ) -> _Failure | None:
        client = call.client
        stream = _Stream(call.reply, hides_usage)
        held = b""  # until it is clear that this is a reply and not an error
        async for piece in response.aiter_bytes():
            held += stream.read(piece)
            if stream.has_data and not stream.starts_with_error:
                await self._pass_piece(call, response, held)
                held = b""
                call.complete = stream.done and not stream.error
        held += stream.end()
        if not stream.has_data:
            text = "The endpoint sent an empty reply."
            return _Failure(
                502, _error_body(502, text), None, text, retried=True, may_have_used=True
            )
        if stream.starts_with_error:
            text = json.dumps(stream.error)
            return self._get_failure(response, held, _get_code(stream.error), text)

        await self._pass_piece(call, response, held)
        if stream.error:
            call.fail("broken_stream", json.dumps(stream.error))
        elif not stream.done and not call.reply.finish_reason:
            call.fail("broken_stream", "The stream stopped without an end.")
        elif stream.unread:
            call.error = f"{stream.unread} piece(s) of the stream could not be read."
        call.complete = call.error_kind is None
        await client.finish()
        return None

    async def _pass_piece(self, call: _Call, response: httpx.Response, data: bytes) -> None:
        if call.client.status is None:
            call.first_piece = _now()
            await call.client.start(response.status_code, {"Content-Type": _get_type(response)})
        await call.client.send(data)

    def _get_failure(
        self, response: httpx.Response, body: bytes, code: int | None, text: str
    ) -> _Failure:
        return _Failure(
            response.status_code,
            body,
            code,
            text or f"HTTP status {response.status_code}",
            _get_type(response),
            response.headers.get("Retry-After"),
            retried=code in RETRIED,
        )


def _get_kind(code: int | None) -> str:
    if code == 429:
        return "rate_limit"
    if code in {401, 402, 403}:
        return "auth"
    # Path and model are fixed here, so a 404 is never the fault of the agent.
    if code and 400 <= code < 500 and code not in {404, 408}:
        return "request"
    return "outage"


def _get_code(error: Any) -> int | None:
    code = error.get("code") if isinstance(error, dict) else None
    return int(code) if re.fullmatch(r"\d{3}", str(code)) else None


def _get_type(response: httpx.Response) -> str:
    return response.headers.get("Content-Type", "application/octet-stream")


def _get_opening(messages: list[Any]) -> list[Any]:
    """The first system message and the first user message, None for a missing one."""

    def first(*roles: str) -> Any:
        found = (m for m in messages if isinstance(m, dict) and m.get("role") in roles)
        return next(found, None)

    return [first("system", "developer"), first("user")]


def _read_usage(usage: dict[str, Any]) -> dict[str, int]:
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": int(usage.get("total_tokens") or prompt + completion),
        "cached_tokens": int(details.get("cached_tokens") or 0),
    }


def _read_retry_after(value: str | None) -> float:
    """Seconds, from a number or a date. 0 if there is none that can be read."""
    if not value:
        return 0.0
    if re.fullmatch(r"\d+(\.\d+)?", value.strip()):
        return float(value)
    try:
        until = parsedate_to_datetime(value)
        until = until if until.tzinfo else until.replace(tzinfo=timezone.utc)
        return max(0.0, (until - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError):
        return 0.0


def _error_body(status: int, message: str) -> bytes:
    kind = "invalid_request_error" if status < 500 else "upstream_error"
    error = {"message": message, "type": kind, "param": None, "code": status}
    return json.dumps({"error": error}).encode("ascii")


def _hash(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]
