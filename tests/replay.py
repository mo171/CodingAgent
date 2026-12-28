"""Replies in the exact bytes of a provider, played back from a file without a network.

The files named constructed-* are NOT recorded: they were written by hand after the
documented form of a stream. Only a file whose "source" is "recorded from a provider" shows
what a provider really sent. There is none yet.

The bytes go through the real openai client into LLMClient, so everything that reads them
is tested. Nothing here is ever skipped: a recording that is missing, that was not used, or
that belongs to another request fails the test.

    python -m tests.replay --record NAME --prompt "..."    # one real request
        --model NAME    another model than the one in config.toml
        --tools         offer the tools of the agent
        --whole         one reply in one piece, as for a summary

Before a recording is written, keys and private folders are replaced, and what still looks
like one stops it: then there is no file. Read the file before you commit it. "expect" is
what the client made of the bytes at that time, so compare it with the lines by eye.

"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path, PurePath
import re
from typing import Any, AsyncIterator

import httpx
import openai

from client.llm_client import LLMClient
from client.response import StreamEventType
from config.config import Config

RECORDINGS = Path(__file__).with_name("recordings")
ENDPOINT = "/chat/completions"
KEPT_HEADERS = ("content-type", "retry-after")
RECORDED = "recorded from a provider"
CONSTRUCTED = "constructed after the documented form, not recorded"
SOURCES = {RECORDED, CONSTRUCTED}


# ── What the client made of a reply ───────────────────────


@dataclass
class Reply:
    text: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)
    stop: str | None = None
    finish_reason: str | None = None
    error: str | None = None
    retry_after: float | None = None
    usage: dict[str, int] | None = None
    # Neighbouring pieces of the same text are joined: how a provider cuts is no matter.
    events: list[tuple] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        """What a recording expects. An id that the harness made up differs each time."""
        shown = {k: v for k, v in asdict(self).items() if v and k != "events"}
        for call in shown.get("calls", []):
            if re.fullmatch(r"call_[0-9a-f]{12}", call["id"]):
                call["id"] = "made up"
        return shown

    def _add(self, *event: str) -> None:
        *kind, content = event
        if self.events and list(self.events[-1][:-1]) == kind:
            content = self.events.pop()[-1] + content
        self.events.append((*kind, content))


async def ask(
    client: LLMClient,
    messages: list[dict[str, Any]] | None = None,
    tools: list[dict[str, Any]] | None = None,
    stream: bool = True,
) -> Reply:
    reply = Reply()
    messages = messages or [{"role": "user", "content": "hello"}]
    async for event in client.chat_completion(messages, tools, stream):
        if event.text_delta:
            reply.text += event.text_delta.content
            reply._add("text", event.text_delta.content)
        if event.type is StreamEventType.TOOL_CALL_START:
            reply.events.append(("start", event.tool_call_delta.call_id, event.tool_call_delta.name))
        elif event.type is StreamEventType.TOOL_CALL_DELTA:
            delta = event.tool_call_delta
            reply._add("arguments", delta.call_id, delta.arguments_delta)
        elif event.type is StreamEventType.TOOL_CALL_COMPLETE:
            call = event.tool_call
            reply.calls.append(
                {"id": call.call_id, "name": call.name, "arguments": call.arguments}
            )
        elif event.type in {StreamEventType.MESSAGE_COMPLETE, StreamEventType.ERROR}:
            reply.stop = event.stop.value
            reply.finish_reason = event.finish_reason
            reply.error = event.error
            reply.retry_after = event.retry_after
            reply.usage = event.usage and asdict(event.usage)
    return reply


# ── The file ──────────────────────────────────────────────


@dataclass
class Exchange:
    method: str
    path: str
    body: dict[str, Any]
    status: int
    headers: dict[str, str]
    lines: list[str]  # joined with "\n" they are the body, byte for byte
    breaks_off: bool = False  # the connection was lost after these lines


@dataclass
class Recording:
    name: str
    about: str
    source: str
    exchanges: list[Exchange]
    expect: dict[str, Any]

    def to_text(self) -> str:
        shown = asdict(self)
        shown.pop("name")
        shown["exchanges"] = [
            {
                "request": {"method": e.method, "path": e.path, "body": e.body},
                "response": {
                    "status": e.status,
                    "headers": e.headers,
                    "lines": e.lines,
                    "breaks_off": e.breaks_off,
                },
            }
            for e in self.exchanges
        ]
        return json.dumps(shown, indent=1, ensure_ascii=False) + "\n"


def load(name: str, folder: Path = RECORDINGS) -> Recording:
    file = folder / f"{name}.json"
    if not file.is_file():
        raise AssertionError(
            f"There is no recording {name}. Make it: python -m tests.replay --record {name} "
            '--prompt "..."'
        )
    try:
        data = json.loads(file.read_text("utf-8"))
        exchanges = [
            Exchange(**{**one.pop("request"), **one.pop("response")}, **one)
            for one in data.pop("exchanges")
        ]
        recording = Recording(name=name, exchanges=exchanges, **data)
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise AssertionError(f"{file.name} is not a recording: {type(e).__name__}: {e}") from e
    if recording.source not in SOURCES or not recording.about or not recording.exchanges:
        raise AssertionError(f"{file.name} needs 'about', 'source' {sorted(SOURCES)} and exchanges")
    return recording


# ── Playing ───────────────────────────────────────────────


def find_differences(recorded: Any, sent: Any, place: str = "body") -> list[str]:
    if isinstance(recorded, dict) and isinstance(sent, dict):
        found = []
        for key in [*recorded, *(k for k in sent if k not in recorded)]:
            inner = f"{place}.{key}"
            if key not in sent:
                found.append(f"{inner} is missing")
            elif key not in recorded:
                found.append(f"{inner} is new: {_short(sent[key])}")
            else:
                found += find_differences(recorded[key], sent[key], inner)
        return found
    if isinstance(recorded, list) and isinstance(sent, list) and len(recorded) == len(sent):
        pairs = enumerate(zip(recorded, sent))
        return [d for n, pair in pairs for d in find_differences(*pair, f"{place}[{n}]")]
    if type(recorded) is type(sent) and recorded == sent:
        return []
    return [f"{place}: recorded {_short(recorded)}, sent {_short(sent)}"]


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 120 else f"{text[:120]}... ({len(text)} characters)"


class _Body(httpx.AsyncByteStream):
    def __init__(self, exchange: Exchange):
        self.exchange = exchange

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield "\n".join(self.exchange.lines).encode("utf-8")
        if self.exchange.breaks_off:
            raise httpx.ReadError("The connection was lost, as in the recording")


class Player(httpx.AsyncBaseTransport):
    """Answers with the recording. The openai client turns every error of a transport into
    an error of the connection, which the harness handles. So what is wrong is kept, and
    raised at the end of the `with` block, whatever happened in it."""

    def __init__(self, recording: Recording):
        self.recording = recording
        self.left = list(recording.exchanges)
        self.problems: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        sent = json.loads(await request.aread())
        if not self.left:
            self.problems.append(f"one request too many: {request.method} {request.url.path}")
            raise httpx.ConnectError("No recording is left")
        exchange = self.left.pop(0)
        differences = [
            f"{what}: recorded {recorded}, sent {now}"
            for what, recorded, now in (
                ("method", exchange.method, request.method),
                ("path", exchange.path, request.url.path),
            )
            if recorded != now
        ]
        differences += find_differences(exchange.body, sent)
        if differences:
            self.problems.append("another request: " + "; ".join(differences))
            raise httpx.ConnectError("The recording belongs to another request")
        return httpx.Response(exchange.status, headers=exchange.headers, stream=_Body(exchange))

    def client(self, config: Config | None = None) -> LLMClient:
        """A client for the model and the address of the recording."""
        first = self.recording.exchanges[0]
        if config is None:
            chosen = {k: first.body[k] for k in ("temperature",) if k in first.body}
            config = Config(model={"name": first.body["model"], **chosen})
        return connect(config, self, f"http://replay.test{first.path.removesuffix(ENDPOINT)}")

    def __enter__(self) -> Player:
        return self

    def __exit__(self, kind: Any, error: Any, traceback: Any) -> None:
        problems = list(self.problems)
        if self.left and (error is None or problems):
            problems.append(f"{len(self.left)} recorded requests were never sent")
        if problems:
            raise AssertionError(f"{self.recording.name}: {'. '.join(problems)}") from error


def play(name: str, folder: Path = RECORDINGS) -> Player:
    return Player(load(name, folder))


def connect(
    config: Config, transport: httpx.AsyncBaseTransport, base_url: str | None, key: str = "none"
) -> LLMClient:
    client = LLMClient(config)
    client._client = openai.AsyncOpenAI(
        api_key=key,
        base_url=base_url,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=transport, timeout=120),
    )
    return client


async def play_again(name: str, folder: Path = RECORDINGS) -> tuple[Recording, Reply]:
    """Ask what was asked then, and read the recorded bytes."""
    with play(name, folder) as player:
        body = player.recording.exchanges[0].body
        tools = [tool["function"] for tool in body.get("tools", [])]
        reply = await ask(player.client(), body["messages"], tools or None, body["stream"])
    return player.recording, reply


# ── Secrets ───────────────────────────────────────────────


class Suspicious(Exception):
    """There is no recording, because it would hold something private."""


SECRETS = {
    "a key of NVIDIA": r"nvapi-[\w-]{6,}",
    "a key of OpenAI or OpenRouter": r"\bsk-[\w-]{8,}",
    "a key of GitHub": r"\b(gh[pousr]_\w{16,}|github_pat_\w{16,})",
    "a key of AWS": r"\b(AKIA|ASIA)[0-9A-Z]{12,}",
    "a bearer token": r"(?i)\bbearer\s+[\w.~+/=-]{8,}",
    "a private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----(.*?-----END [A-Z ]*PRIVATE KEY-----)?",
}
# The start alone is enough to stop: the rest may have another form than expected.
TRACES = {
    "the start of a key": r"nvapi-|\bsk-\w|\bgh[pousr]_|\bgithub_pat_|\b(AKIA|ASIA)[0-9A-Z]{4}",
    "a bearer token": r"(?i)\bbearer\s+(?!token)\S",
    "a private key": r"PRIVATE KEY-----",
    "the folder of a user": r"(?i)[\\/]+(users|home)[\\/]+(?!~)\w",
}


def _forms(text: str) -> set[str]:
    """A text as it is, and as it looks in JSON inside of JSON: the arguments of a call are
    text in a line, and the line is text in the recording."""
    forms = {text}
    for ascii_only in (True, False):
        form = text
        for _ in range(4):
            form = json.dumps(form, ensure_ascii=ascii_only)[1:-1]
            forms.add(form)
    return forms


def _home_forms(home: PurePath) -> set[str]:
    posix = home.as_posix()
    places = {str(home), posix}
    if home.drive:
        places.add(f"/{home.drive[0].lower()}{posix[2:]}")  # as Git Bash writes it
    return {form for place in places for form in _forms(place)}


def redact(text: str, keys: list[str], home: PurePath) -> str:
    for key in filter(None, keys):
        for form in sorted(_forms(key), key=len, reverse=True):
            text = text.replace(form, "[key]")
    for place in sorted(_home_forms(home), key=len, reverse=True):
        text = re.sub(re.escape(place), "~", text, flags=re.IGNORECASE)
    for pattern in SECRETS.values():
        text = re.sub(pattern, "[secret]", text, flags=re.DOTALL)
    return text


def find_secrets(text: str, keys: list[str], home: PurePath) -> list[str]:
    """What is still in there, by its kind. The secret itself is never named."""
    found = [what for what, pattern in TRACES.items() if re.search(pattern, text)]
    if any(form in text for key in filter(None, keys) for form in _forms(key)):
        found.append("the configured key")
    if any(place.lower() in text.lower() for place in _home_forms(home)):
        found.append("the home folder")
    return found


def _join_pieces(lines: list[str]) -> str:
    """All texts of a stream in one: a key that the model repeats arrives in pieces, and
    no single line shows it."""
    joined: dict[str, str] = {}

    def add(value: Any, place: str) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                add(inner, f"{place}.{key}")
        elif isinstance(value, list):
            for inner in value:
                # Parallel calls arrive mixed. Their index tells them apart.
                number = inner.get("index", "") if isinstance(inner, dict) else ""
                add(inner, f"{place}[{number}]")
        elif isinstance(value, str):
            joined[place] = joined.get(place, "") + value

    for line in lines:
        try:
            add(json.loads(line.removeprefix("data:")), "")
        except ValueError:
            joined["other"] = joined.get("other", "") + line + "\n"
    return "\n".join(joined.values())


def save(
    recording: Recording,
    folder: Path = RECORDINGS,
    keys: list[str] | None = None,
    home: PurePath | None = None,
) -> Path:
    keys, home = keys or [], home or Path.home()
    file = folder / f"{recording.name}.json"
    if not re.fullmatch(r"[a-z0-9-]+", recording.name):
        raise ValueError("A name has only small letters, digits and '-'")
    if file.exists():
        raise FileExistsError(f"{file.name} exists. Remove it first, or take another name")

    text = redact(recording.to_text(), keys, home)
    clean = json.loads(text)
    lines = [line for e in clean["exchanges"] for line in e["response"]["lines"]]
    found = find_secrets(text, keys, home)
    # Also without the escapes of JSON, and with the pieces of the stream joined.
    found += find_secrets(_join_pieces([text]), keys, home)
    found += find_secrets(_join_pieces(lines), keys, home)
    if found:
        raise Suspicious(f"Nothing was written. It still holds {', '.join(sorted(set(found)))}")
    folder.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8", newline="\n")
    return file


# ── Recording ─────────────────────────────────────────────


class Recorder(httpx.AsyncBaseTransport):
    """Passes everything on and writes it down. Headers of the request hold the key, so
    they are never looked at."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self.inner = inner
        self.exchanges: list[Exchange] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        response = await self.inner.handle_async_request(request)
        content, breaks_off = b"", False
        try:
            async for piece in response.aiter_bytes():
                content += piece
        except httpx.TransportError:
            breaks_off = True
        finally:
            await response.aclose()
        exchange = Exchange(
            request.method,
            request.url.path,
            body,
            response.status_code,
            {k: response.headers[k] for k in KEPT_HEADERS if k in response.headers},
            content.decode("utf-8").split("\n"),
            breaks_off,
        )
        self.exchanges.append(exchange)
        return httpx.Response(exchange.status, headers=exchange.headers, stream=_Body(exchange))

    async def aclose(self) -> None:
        await self.inner.aclose()


async def record(
    name: str,
    config: Config,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    stream: bool = True,
    *,
    about: str = "",
    source: str = RECORDED,
    transport: httpx.AsyncBaseTransport | None = None,
    folder: Path = RECORDINGS,
) -> Path:
    recorder = Recorder(transport or httpx.AsyncHTTPTransport())
    client = connect(config, recorder, config.base_url, config.api_key or "none")
    try:
        reply = await ask(client, messages, tools, stream)
    finally:
        await client.close()
    if not recorder.exchanges:
        raise RuntimeError(f"No answer came, so there is nothing to keep: {reply.error}")
    about = about or f"One real reply of {config.model_name}"
    recording = Recording(name, about, source, recorder.exchanges, reply.summary())
    return save(recording, folder, [config.api_key or ""])


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.replay")
    parser.add_argument("--record", metavar="NAME", required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--model")
    parser.add_argument("--tools", action="store_true")
    parser.add_argument("--whole", action="store_true")
    chosen = parser.parse_args(arguments)

    from config.loader import load_config
    from tools.registry import create_default_registry

    config = load_config(Path(__file__).resolve().parent.parent)
    if chosen.model:
        config.model_name = chosen.model
    tools = create_default_registry(config).get_schemas() if chosen.tools else None
    messages = [{"role": "user", "content": chosen.prompt}]
    try:
        file = asyncio.run(record(chosen.record, config, messages, tools, not chosen.whole))
    except (Suspicious, OSError, ValueError, RuntimeError) as e:
        raise SystemExit(str(e))
    print(f"{file}\nRead it before you commit it.")


if __name__ == "__main__":
    main()
