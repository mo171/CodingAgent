"""A scripted language model, so the agent can be tested without a network."""

import functools
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any, Callable
import unittest
from unittest import mock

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
