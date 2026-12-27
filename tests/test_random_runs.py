"""Random trouble, fixed rules.

Each run is a short conversation in which the model and the tools misbehave at random:
replies that are cut off or empty, errors, broken arguments, huge results, Ctrl+C, a
small window. Sometimes the model asks the user something. Whatever happens, the rules below must hold. This finds the relatives of
known faults that nobody thought of.

A failure names its seed. RANDOM_SEED=<seed> repeats exactly that run, and
RANDOM_RUNS=<number> changes how many there are. RANDOM_START=<seed> begins elsewhere, so
that several processes can share the work.
"""

import asyncio
import json
import os
import random
from unittest import mock

import httpx
import openai
from pydantic import BaseModel

from agent.agent import Agent
from agent.events import AgentEventType
from config.config import ModelConfig
from tests.helpers import (
    AgentTestCase,
    FakeModel,
    finish,
    full_response,
    text,
    tool_call,
    usage,
)
from safety.effects import Effects
from tools.base import Tool, ToolKind, ToolResult
from utils.text import count_tokens
from workspace.workspace import Changed, Ran

RUNS = int(os.environ.get("RANDOM_RUNS", 60))
START = int(os.environ.get("RANDOM_START", 0))
ONLY_SEED = os.environ.get("RANDOM_SEED")

WINDOW = 24_000
MAX_TURNS = 10
PROMPTS = 3
# How many requests one prompt may cost, with every recovery and summary.
MAX_REQUESTS = MAX_TURNS * 3
REQUEST = httpx.Request("POST", "http://model.test")


class TroubleParams(BaseModel):
    kind: str
    size: int = 0


class TroubleTool(Tool):
    """Every result starts and ends with a mark, so one can see whether it arrived."""

    name = "trouble"
    description = "Misbehaves"
    kind = ToolKind.READ
    schema = TroubleParams

    def __init__(self, config):
        super().__init__(config)
        self.made = 0
        self.unread: list[str] = []
        # What a run that ends now should say about the checks.
        self.truth = ""

    def effects(self, params, cwd):
        return Effects()

    async def execute(self, invocation):
        params = TroubleParams(**invocation.params)
        if params.kind == "crash":
            raise OSError("disk full")
        if params.kind == "ctrl_c":
            raise asyncio.CancelledError
        facts = invocation.workspace.facts
        if params.kind == "change":
            facts.append(Changed(("a.py",)))
            self.truth = "no test"
        if params.kind in {"pass", "fail"}:
            code = int(params.kind == "fail")
            facts.append(Ran("pytest", code))
            if self.truth:
                self.truth = f"`pytest` (exit code {code})"
        self.made += 1
        first, last = f"<first {self.made}>", f"<last {self.made}>"
        self.unread += [first, last]
        output = f"{first}\n" + "some words here\n" * params.size + last
        if params.kind == "error":
            return ToolResult.error_result("It failed", output)
        return ToolResult.success_result(output)


class Run:
    """One random conversation and every rule it broke."""

    def __init__(self, seed: int):
        self.random = random.Random(seed)
        self.seed = seed
        self.prompt = ""
        self.requests = 0
        self.broken: dict[str, str] = {}
        self.answers: list[str] = []

    def breaks(self, rule: str, what: str) -> None:
        self.broken.setdefault(rule, f"seed {self.seed}: {what}")

    def answer(self, request):
        self.requests += 1
        if "tools" not in request:
            return self.random.choice(
                [full_response("SUMMARY"), full_response(""), self.error()]
            )
        self.check(request)
        reply = self.reply(request)
        if not isinstance(reply, Exception) and not any(
            isinstance(chunk, BaseException) for chunk in reply
        ):
            self.tool.unread = []  # the model has read them and answered
        return reply

    def answer_question(self, question) -> str | None:
        if self.random.random() < 0.2:
            return None
        self.answers.append(f"<answer {len(self.answers)}>")
        return self.answers[-1]

    def error(self):
        if self.random.random() < 0.5:
            return openai.APIConnectionError(request=REQUEST)
        return openai.APIError("Provider returned error", REQUEST, body={"code": 502})

    def reply(self, request):
        self.last_reply = "trouble"
        choice = self.random.random()
        if choice < 0.05:
            return self.error()
        if choice < 0.10:
            return [text("Let me "), self.error()]
        if choice < 0.15:
            return [text("Let me "), asyncio.CancelledError()]
        if choice < 0.20:
            return [finish("stop")]
        if choice < 0.25:
            return [text("Half a sen"), finish("length")]
        if choice < 0.30:
            return [tool_call("trouble", '{"kind": "o'), finish("length")]
        if choice < 0.40:
            self.last_reply = "done"
            return [text("Done"), finish("stop"), *self.usage(request)]

        calls = []
        for index in range(self.random.choice([1, 1, 2, 3])):
            kind = self.random.choices(
                ["ok", "error", "crash", "ctrl_c", "change", "pass", "fail"],
                [40, 15, 10, 5, 12, 10, 8],
            )[0]
            size = self.random.choice([0, 10, 500, 3_000, 20_000])
            name = "no_such_tool" if self.random.random() < 0.05 else "trouble"
            arguments = {"kind": kind, "size": size}
            if self.random.random() < 0.15:
                name, arguments = "ask_user", {"question": f"Question {self.requests}?"}
            call_id = f"call_{self.requests}_{index}"
            calls.append(tool_call(name, arguments, id=call_id, index=index))
        words = [text("Looking. ")] if self.random.random() < 0.5 else []
        return [*words, *calls, finish("tool_calls"), *self.usage(request)]

    def usage(self, request):
        """Some providers never say how much was used."""
        if self.seed % 3 == 0:
            return []
        return [usage(self.size(request) + 10)]

    def size(self, request) -> int:
        """As a provider counts: the texts, the calls and the tools."""
        parts = [json.dumps(request["tools"])]
        for message in request["messages"]:
            parts += [message.get("content") or "", json.dumps(message.get("tool_calls"))]
        return sum(map(count_tokens, parts))

    def check(self, request) -> None:
        messages = request["messages"]
        shown = json.dumps(messages)

        waiting: list[str] = []
        for message in messages:
            if message["role"] == "tool":
                if message["tool_call_id"] not in waiting:
                    self.breaks("pairs", "a result without its call")
                else:
                    waiting.remove(message["tool_call_id"])
                continue
            if waiting:
                self.breaks("pairs", "a call without its result")
            waiting = [call["id"] for call in message.get("tool_calls", [])]
        if waiting:
            self.breaks("pairs", "a call without its result")

        lost = [mark for mark in self.tool.unread if mark not in shown]
        if lost:
            self.breaks("unread", f"{lost} never reached the model")
        lost = [answer for answer in self.answers[-10:] if answer not in shown]
        if lost:
            self.breaks("answers", f"{lost} is forgotten")
        if self.prompt not in shown:
            self.breaks("prompt", "the request of the user is not complete")
        size = self.size(request)
        if size > WINDOW:
            self.breaks("fits", f"{size} tokens in a window of {WINDOW}")

    async def go(self, config) -> None:
        async with Agent(config, question_callback=self.answer_question) as agent:
            agent.session.client._client = FakeModel(self.answer)
            self.tool = TroubleTool(config)
            agent.session.tool_registry.register(self.tool)
            for number in range(PROMPTS):
                detail = "with a detail " * self.random.choice([1, 200])
                self.prompt = f"Request {number} {detail}END-{number}"
                await self.ask(agent)

    async def ask(self, agent) -> None:
        before = self.requests
        self.tool.truth = ""
        events = []
        try:
            async for event in agent.run(self.prompt):
                events.append(event)
        except asyncio.CancelledError:
            return
        except Exception as e:
            self.breaks("ends", f"crashed with {type(e).__name__}: {e}")
            return
        finally:
            used = self.requests - before
            if used > MAX_REQUESTS:
                self.breaks("ends", f"{used} requests for one prompt")
        ends = sum(event.type == AgentEventType.AGENT_END for event in events)
        if ends != 1 or events[-1].type != AgentEventType.AGENT_END:
            self.breaks("ends", f"{ends} ends, the last event is {events[-1].type}")
            return

        outcome = events[-1].data["outcome"]
        if outcome.completed != (self.last_reply == "done"):
            self.breaks("honest", f"{outcome} after the reply '{self.last_reply}'")
        if outcome.completed and not outcome.answer:
            self.breaks("honest", f"{outcome}")
        if bool(outcome.reason) == outcome.completed:
            self.breaks("honest", f"{outcome}")
        truth = self.tool.truth
        if outcome.completed and (truth not in outcome.checks or bool(truth) != bool(outcome.checks)):
            self.breaks("honest", f"{outcome}, but the truth is {truth!r}")


class RandomRunTests(AgentTestCase):
    results: list[Run] | None = None

    async def assert_rule(self, rule: str) -> None:
        runs = await self.get_runs()
        broken = [run.broken[rule] for run in runs if rule in run.broken]
        self.assertFalse(broken, f"{len(broken)} of {len(runs)} runs. {broken[:1]}")

    async def get_runs(self) -> list[Run]:
        """The runs are made once. Each test then looks at one rule."""
        cls = type(self)
        if cls.results is None:
            seeds = [int(ONLY_SEED)] if ONLY_SEED else range(START, START + RUNS)
            model = ModelConfig(name="test/model", context_window=WINDOW)
            config = self.config(model=model, max_turns=MAX_TURNS)
            results = []
            with mock.patch("logging.Logger.exception"):
                for seed in seeds:
                    run = Run(seed)
                    await run.go(config)
                    results.append(run)
            cls.results = results
        return cls.results

    async def test_every_run_ends_once_and_does_not_go_on_forever(self):
        await self.assert_rule("ends")

    async def test_only_a_finished_answer_counts_as_completed(self):
        await self.assert_rule("honest")

    async def test_every_call_has_exactly_one_result(self):
        await self.assert_rule("pairs")

    async def test_every_result_reaches_the_model(self):
        await self.assert_rule("unread")

    async def test_no_answer_of_the_user_is_forgotten(self):
        await self.assert_rule("answers")

    async def test_the_request_is_always_there_word_for_word(self):
        await self.assert_rule("prompt")

    async def test_every_request_fits_the_window(self):
        await self.assert_rule("fits")
