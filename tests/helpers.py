"""A scripted language model, so the agent can be tested without a network."""

from dataclasses import fields
import functools
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any, Callable, TypeVar
import unittest
from unittest import mock

import httpx
import openai

os.environ["API_KEY"] = "test-key"
os.environ["MODEL"] = "test/model"

from agent.agent import Agent
from config.config import Config
from context.conversation import Conversation
from hooks.hook_system import HookSystem
from safety.approval import ApprovalManager
from tools.base import ToolResult
from tools.registry import create_default_registry
from utils.paths import resolve_path


def _chunk(content: str | None = None, tool_calls: list | None = None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(delta=delta, finish_reason=None)
    return SimpleNamespace(usage=None, choices=[choice])


def text(content: str):
    return _chunk(content=content)


def tool_fragment(
    arguments: str | None, name: str | None = None, id: str | None = None, index=0
):
    function = SimpleNamespace(name=name, arguments=arguments)
    return _chunk(
        tool_calls=[SimpleNamespace(index=index, id=id, function=function)]
    )


def tool_call(name: str, arguments: dict | str | None = None, id="call_1", index=0):
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments or {})
    return tool_fragment(arguments, name=name, id=id, index=index)


def finish(reason: str):
    """The last chunk of a reply: why the model stopped."""
    chunk = _chunk()
    chunk.choices[0].finish_reason = reason
    return chunk


def usage(total_tokens: int = 110, details: bool = True):
    return SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=total_tokens - 10,
            completion_tokens=10,
            total_tokens=total_tokens,
            prompt_tokens_details=(
                SimpleNamespace(cached_tokens=4) if details else None
            ),
        ),
    )


def full_response(content: str):
    """A reply that is not streamed. Summarising the history uses this form."""
    message = SimpleNamespace(content=content, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=usage().usage,
    )


class FakeModel:
    """Answers each request with the next scripted reply.

    A reply is a list of chunks, a full response, or an exception to raise. An
    exception inside a list is raised in the middle of the stream. Instead of a list
    of replies, a function can answer: it gets the request and returns the reply.

    Like a real provider it always says why it stopped, unless the reply does. An
    error at the end of the list repeats: the provider stays down.
    """

    def __init__(self, replies: list[Any] | Callable[[dict[str, Any]], Any]):
        self.answer = replies if callable(replies) else None
        self.replies = [] if callable(replies) else list(replies)
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **kwargs):
        # A copy, because the agent keeps changing the same message list.
        self.requests.append(json.loads(json.dumps(kwargs)))
        if self.answer:
            reply = self.answer(self.requests[-1])
        elif len(self.replies) == 1 and isinstance(self.replies[0], Exception):
            reply = self.replies[0]
        else:
            reply = self.replies.pop(0)

        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, list):
            return self._stream(reply)
        return reply

    async def _stream(self, chunks: list[Any]):
        reason = "stop"
        for chunk in chunks:
            if isinstance(chunk, BaseException):
                raise chunk
            for choice in chunk.choices:
                if choice.delta.tool_calls:
                    reason = "tool_calls"
                if choice.finish_reason:
                    reason = None
            yield chunk
        if reason:
            yield finish(reason)

    async def close(self):
        pass


def open_fault(step: int):
    """Marks a test for a known fault that is not fixed yet.

    The fault shows as a skipped test. Once it is fixed the test fails until this
    mark is removed, and from then on the fault cannot come back unnoticed. Only a
    failed assertion counts as the fault: a test that crashes is a broken test.
    """

    def decorate(test):
        @functools.wraps(test)
        async def run(self, *args):
            try:
                await test(self, *args)
            except AssertionError as fault:
                if os.environ.get("SHOW_OPEN_FAULTS"):
                    raise
                message = " ".join(str(fault).split())[-120:]
                raise unittest.SkipTest(f"open fault, step {step}: {message}")
            raise AssertionError("This fault is fixed. Remove @open_fault to keep it so.")

        return run

    return decorate


class AgentTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.cwd = self.root / "project"
        self.data = self.root / "data"
        self.cwd.mkdir()
        self.data.mkdir()

        # The agent waits before it tries again. The tests do not.
        patcher = mock.patch("agent.run.pause", mock.AsyncMock())
        self.pause = patcher.start()
        self.addCleanup(patcher.stop)

        # Never the folders that the developer trusts.
        store = self.root / "trusted_folders.json"
        patcher = mock.patch("safety.trust.get_store", return_value=store)
        patcher.start()
        self.addCleanup(patcher.stop)

        # Nor the settings that the developer has for all projects.
        nowhere = self.root / "no-config.toml"
        patcher = mock.patch("config.loader.get_system_config_path", return_value=nowhere)
        patcher.start()
        self.addCleanup(patcher.stop)

        # A request that breaks a rule is an error here, not only a line in the log.
        patcher = mock.patch.object(Conversation, "strict", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def config(self, **settings) -> Config:
        defaults = {"cwd": self.cwd, "data_dir": self.data, "final_check": False}
        return Config(**{**defaults, **settings})

    async def run_agent(self, replies, *prompts, config=None, callback=None):
        """Run the agent and return (events, model, messages)."""
        model = FakeModel(replies)
        events = []

        async with Agent(config or self.config(), callback) as agent:
            agent.session.client._client = model
            for prompt in prompts or ["hello"]:
                events += [event async for event in agent.run(prompt)]
            messages = agent.session.conversation.messages()

        return events, model, messages

    async def invoke(
        self, name, params, config=None, answer=None, seen=True
    ) -> ToolResult:
        """Run one tool. With `answer`, go through approval and reply with it. With
        `seen`, a file to change counts as read by the model."""
        config = config or self.config()
        registry = create_default_registry(config)
        if seen and name in {"edit", "write_file"}:
            path = resolve_path(config.cwd, params["path"])
            if path.is_file():
                try:
                    content = registry.workspace.read(path)
                    registry.workspace.mark_seen(path, content, 1, 10_000)
                except ValueError:
                    pass  # no text file
        self.questions = []
        approval_manager = None

        if answer is not None:

            def ask(confirmation):
                self.questions.append(confirmation)
                return answer

            approval_manager = ApprovalManager(config, ask)

        return await registry.invoke(
            name, params, config.cwd, HookSystem(config), approval_manager
        )


# ── Real bytes instead of finished objects ────────────────


def to_chunk(delta: dict | None = None, finish: str | None = None, **more) -> dict:
    """One chunk of a stream as a provider writes it. `more` replaces whole fields."""
    choice = {"index": 0, "delta": delta or {}, "finish_reason": finish}
    kind = "chat.completion.chunk"
    start = {"id": "1", "object": kind, "created": 1, "model": "m", "choices": [choice]}
    return start | more


def to_stream(*chunks: dict | str) -> bytes:
    """The body of a reply. A text is a line of its own, as it is."""
    lines = [c if isinstance(c, str) else f"data: {json.dumps(c)}" for c in chunks]
    return "".join(f"{line}\n\n" for line in [*lines, "data: [DONE]"]).encode("utf-8")


class Pieces(httpx.AsyncByteStream):
    """A body that arrives in exactly these pieces."""

    def __init__(self, *pieces: bytes):
        self.pieces = pieces

    async def __aiter__(self):
        for piece in self.pieces:
            yield piece


class WireModel:
    """The real openai client between the agent and the bytes of a provider, without a
    network. FakeModel hands over finished objects, so it hides what goes wrong while a
    request is written or a reply is read. The last body repeats."""

    def __init__(self, *bodies: bytes | Pieces, kind: str = "text/event-stream"):
        self.bodies = list(bodies)
        self.kind = kind
        self.requests: list[dict[str, Any]] = []
        self.client = openai.AsyncOpenAI(
            api_key="test",
            base_url="http://model.test/v1",
            max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(self._answer)),
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        body = self.bodies.pop(0) if len(self.bodies) > 1 else self.bodies[0]
        content = {"stream": body} if isinstance(body, Pieces) else {"content": body}
        return httpx.Response(200, headers={"content-type": self.kind}, **content)


# ── Tables of cases ───────────────────────────────────────

CASES = Path(__file__).with_name("cases")
Case = TypeVar("Case")


def _refuse_repeated(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    names = [name for name, _ in pairs]
    if len(set(names)) < len(names):
        raise AssertionError(f"A field is there twice: {names}")
    return dict(pairs)


def load_cases(name: str, kind: type[Case], folder: Path = CASES) -> list[Case]:
    """The table tests/cases/<name>.json as objects of a dataclass. A misspelled field
    would test nothing, so a field that `kind` does not have fails, and so does one that
    no case uses, and a case that does not say why it is there."""
    text = (folder / f"{name}.json").read_text("utf-8")
    rows = json.loads(text, object_pairs_hook=_refuse_repeated)
    if not rows:
        raise AssertionError(f"{name}.json has no cases")
    known = {field.name for field in fields(kind)}
    used = set()
    cases = []
    for number, row in enumerate(rows, 1):
        if unknown := set(row) - known:
            raise AssertionError(f"{name}.json, case {number}: unknown {sorted(unknown)}")
        if not str(row.get("why", "")).strip():
            raise AssertionError(f"{name}.json, case {number}: it does not say why")
        used |= set(row)
        try:
            cases.append(kind(**row))
        except TypeError as e:
            raise AssertionError(f"{name}.json, case {number}: {e}") from e
    if unused := known - used:
        raise AssertionError(f"{name}.json: no case uses {sorted(unused)}")
    reasons = [row["why"] for row in rows]
    if twice := {why for why in reasons if reasons.count(why) > 1}:
        raise AssertionError(f"{name}.json: the same reason twice: {sorted(twice)}")
    return cases
