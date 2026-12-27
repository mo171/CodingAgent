from __future__ import annotations
import asyncio
from collections import Counter
from dataclasses import dataclass, field, replace
import json
import logging
import random
from time import monotonic
from typing import AsyncGenerator

from agent.check import FinalCheck
from agent.events import AgentEvent
from agent.evidence import Evidence
from agent.outcome import Outcome, Status
from agent.progress import Progress
from agent.session import Session
from client.response import (
    RAW_ARGUMENTS_KEY,
    StreamEvent,
    StreamEventType,
    TokenUsage,
    ToolCall,
)
from client.stop import Stop
from config.config import Config
from context.summary import build_summary_request, write_summary
from tools.base import ToolResult
from tools.builtin.shell import show_news
from tools.registry import PreparedCall
from utils.text import count_tokens

logger = logging.getLogger(__name__)

CONTINUE_NOTE = (
    "[Harness] Your last reply was cut off before its end. Continue exactly where it "
    "stopped. Do not repeat anything. Work in smaller steps, and write large files in "
    "several parts."
)
EMPTY_NOTE = (
    "[Harness] Your last reply was empty. If the task is done, say what you did. "
    "Otherwise go on."
)
CUT_CALL_NOTE = (
    "[Harness] The arguments were cut off by the output limit. Send the call again with "
    "less in it, for example a large file in several parts."
)
STOPPED_NOTE = (
    "[Harness] The run ends here: {reason}. You have no tools any more. Write the final "
    "answer from what you know: what is done, what is not, and what stopped you. Do not "
    "claim what you did not see."
)
TOO_EARLY = (
    "Not run: it came together with a question, so before you knew the answer. Send it "
    "again if it still fits."
)
# Longer than this, and the user should know instead of waiting.
LONGEST_WAIT_SEC = 60


@dataclass
class Turn:
    """One request to the model and what came back."""

    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    stop: Stop = Stop.FAILED
    finish_reason: str | None = None
    error: str = ""
    retry_after: float | None = None
    usage: TokenUsage | None = None

    def read(self, event: StreamEvent) -> None:
        if event.text_delta:
            self.text += event.text_delta.content
        if event.type == StreamEventType.TOOL_CALL_COMPLETE and event.tool_call:
            self.calls.append(event.tool_call)
        elif event.type == StreamEventType.ERROR:
            self.stop = event.stop
            self.error = event.error or "Unknown error occurred."
            self.retry_after = event.retry_after
        elif event.type == StreamEventType.MESSAGE_COMPLETE:
            self.stop = event.stop
            self.finish_reason = event.finish_reason
            self.usage = event.usage


@dataclass(frozen=True)
class RunTools:
    pass


@dataclass(frozen=True)
class AskAgain:
    wait: float = 0
    note: str | None = None


@dataclass(frozen=True)
class AskShorter:
    """The provider says the request is too long. Make room and ask again."""


@dataclass(frozen=True)
class Finish:
    outcome: Outcome


Step = RunTools | AskAgain | AskShorter | Finish


class Limits:
    """How often a problem may happen before the run ends. Only progress refills them,
    so a run cannot go on forever without getting anywhere."""

    ALLOWED = {Stop.CUT_OFF: 3, Stop.EMPTY: 2, Stop.RETRYABLE: 3, Stop.OVERFLOW: 2}

    def __init__(self) -> None:
        self._used: Counter[Stop] = Counter()

    def use(self, problem: Stop) -> int | None:
        """Which time this is, starting with 1, or None if it was once too often."""
        if self._used[problem] >= self.ALLOWED[problem]:
            return None
        self._used[problem] += 1
        return self._used[problem]

    def refill(self) -> None:
        self._used.clear()


def write_report(evidence: Evidence, check: FinalCheck | None) -> str:
    """What the user is told about the checks."""
    if check is None:
        return evidence.report()
    return " ".join(filter(None, [evidence.report(check.tried), check.report()]))


def next_step(
    turn: Turn,
    limits: Limits,
    evidence: Evidence | None = None,
    check: FinalCheck | None = None,
) -> Step:
    """What happens after a reply. The only place that decides it."""

    def fail(reason: str) -> Finish:
        return Finish(Outcome(Status.FAILED, reason))

    match turn.stop:
        case Stop.TOOL_CALLS:
            return RunTools()

        case Stop.DONE:
            if evidence is None:
                return Finish(Outcome(Status.COMPLETED, answer=turn.text))
            if note := evidence.ask():
                return AskAgain(note=note)
            report = write_report(evidence, check)
            if check and check.failed:
                if note := check.ask():
                    return AskAgain(note=note)
                return Finish(Outcome(Status.STOPPED, check.explain(), turn.text, report))
            return Finish(Outcome(Status.COMPLETED, "", turn.text, report))

        case Stop.CUT_OFF:
            # The complete calls can run. The one that was cut off gets an error.
            if turn.calls:
                return RunTools()
            if limits.use(Stop.CUT_OFF):
                return AskAgain(note=CONTINUE_NOTE)
            reason = "The reply was cut off again and again, probably by the output limit"
            return Finish(Outcome(Status.STOPPED, reason))

        case Stop.EMPTY:
            time = limits.use(Stop.EMPTY)
            if time:
                return AskAgain(note=EMPTY_NOTE if time == 1 else None)
            return fail("The model only gave empty replies")

        case Stop.RETRYABLE:
            # What was shown cannot be taken back, so a new try would repeat it.
            time = None if turn.text else limits.use(Stop.RETRYABLE)
            wait = turn.retry_after
            if time is None or (wait or 0) > LONGEST_WAIT_SEC:
                return fail(turn.error or "The model provider failed")
            if wait is None:
                wait = 2 ** (time - 1) * random.uniform(1, 1.25)
            return AskAgain(wait=wait)

        case Stop.FILTERED:
            return fail(
                "The provider's content filter stopped the reply. Trying again will "
                "hardly help. Say it differently"
            )

        case Stop.OVERFLOW:
            if not turn.text and limits.use(Stop.OVERFLOW):
                return AskShorter()
            return fail(f"The request is too long, even shortened. {turn.error}")

        case Stop.AUTH | Stop.FAILED:
            return fail(turn.error or f"Unknown finish reason: {turn.finish_reason}")

    raise ValueError(f"No decision for {turn.stop}")


async def pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


class Run:
    """Works on one message of the user until there is an outcome."""

    def __init__(self, config: Config, session: Session):
        self.config = config
        self.session = session
        self.conversation = session.conversation
        self.trace = session.trace
        self.limits = Limits()
        self.progress = Progress()
        self.evidence = Evidence(
            session.tool_registry.workspace,
            lambda: session.open_todos,
            lambda: session.work,
            lambda: session.plan_is_missing,
        )
        self.check = FinalCheck(config, session, self.evidence)
        self._outcome: Outcome | None = None

    async def go(self, message: str) -> AsyncGenerator[AgentEvent, None]:
        """The events of the run. The last one is always agent_end with the outcome,
        unless the run is cancelled."""
        hooks = self.session.hook_system
        self.trace.write("run", message=message, model=self.config.model_name)
        try:
            # A new message may be the permission for what was refused before.
            self.session.approval_manager.forget_refusals()
            self.session.tool_registry.workspace.begin_request(message)
            await hooks.trigger_before_agent(message)
            yield AgentEvent.agent_start(message)
            self.conversation.add_user(message)

            async for event in self._work():
                yield event
            outcome = self._outcome or Outcome(Status.FAILED, "It ended undecided")
            if outcome.completed:
                self.session.finish_work()
        except asyncio.CancelledError:
            self.trace.write("end", status=Status.CANCELLED)
            self.session.tool_registry.workspace.finish_request()
            raise
        except Exception as e:
            logger.exception("The run crashed")
            outcome = Outcome(Status.FAILED, f"Internal error: {type(e).__name__}: {e}")
        finally:
            await self.check.close()

        self.session.tool_registry.workspace.finish_request()
        self.trace.write(
            "end",
            status=outcome.status,
            reason=outcome.reason,
            answer=outcome.answer,
            checks=outcome.checks,
        )
        if outcome.status is Status.FAILED:
            await hooks.trigger_on_error(RuntimeError(outcome.reason))
        if not outcome.completed:
            yield AgentEvent.agent_error(outcome.reason)
        await hooks.trigger_after_agent(message, outcome)
        yield AgentEvent.agent_end(outcome)

    async def _work(self) -> AsyncGenerator[AgentEvent, None]:
        """Ask the model and do what it says, until next_step() has an outcome."""
        max_turns = self.config.max_turns
        answer = ""  # a reply that was cut off arrives in several parts

        for number in range(1, max_turns + 1):
            self.session.increment_turn()
            self.session.update_prompt()
            await self._tell_what_ended()
            schemas = self.session.tool_registry.get_schemas()
            await self._make_room(schemas)

            turn = Turn()
            async for event in self._ask(turn, schemas):
                yield event
            self._remember(turn)
            if turn.text:
                yield AgentEvent.text_complete(turn.text)

            if number == max_turns:
                # Nobody could answer any more.
                self.evidence.stop_asking()
                self.check.stop_asking()
            step = next_step(turn, self.limits, self.evidence)
            if (
                isinstance(step, Finish)
                and step.outcome.completed
                and self.check.is_due()
            ):
                async for event in self.check.run(answer + turn.text):
                    yield event
                step = next_step(turn, self.limits, self.evidence, self.check)
            if isinstance(step, Finish):
                if step.outcome.answer is not None:
                    full_answer = answer + turn.text
                    self._outcome = replace(step.outcome, answer=full_answer)
                else:
                    self._outcome = step.outcome
                return

            if isinstance(step, RunTools):
                answer = ""
                async for event in self._run_tools(turn):
                    yield event
                reason = self.progress.end_turn()
                if reason:
                    async for event in self._stop(f"No progress: {reason}"):
                        yield event
                    return
                if self.progress.moved:
                    self.limits.refill()
                continue

            if isinstance(step, AskShorter):
                self.trace.write("again", why=turn.stop, error=turn.error)
                self.conversation.refused()
                continue

            # What it said before it was sent back is not a part of the answer.
            answer = "" if turn.stop is Stop.DONE else answer + turn.text
            self.trace.write(
                "again",
                why=turn.stop,
                wait=step.wait,
                note=step.note,
                error=turn.error,
            )
            if step.note:
                self.conversation.add_note(step.note)
            if step.wait:
                await pause(step.wait)

        async for event in self._stop(f"Maximum turns ({max_turns}) reached"):
            yield event

    async def _tell_what_ended(self) -> None:
        """A server that crashed would otherwise be noticed only by its effects."""
        workspace = self.session.tool_registry.workspace
        ended, changes = await workspace.take_ended()
        for news in ended:
            shown = show_news(news, changes).to_model_output()
            note = f"[Harness] In the background: `{news.command}`. {shown}"
            self.conversation.add_note(note)
            self.trace.write("ended", id=news.id, note=note)

    async def _stop(self, reason: str) -> AsyncGenerator[AgentEvent, None]:
        """End the run, but let the model say first how things stand. The work so far may
        be useful, or even done, and nobody else knows it."""
        self.trace.write("again", why="stopped", wait=0, note=reason, error="")
        self.conversation.add_note(STOPPED_NOTE.format(reason=reason))
        await self._make_room([])
        turn = Turn()
        async for event in self._ask(turn, []):
            yield event
        turn.calls = []  # there are no tools any more
        self._remember(turn)
        if turn.text:
            yield AgentEvent.text_complete(turn.text)
        checks = write_report(self.evidence, self.check)
        self._outcome = Outcome(Status.STOPPED, reason, turn.text or None, checks)

    def _count_tools(self, schemas: list[dict]) -> int:
        return count_tokens(json.dumps(schemas), self.config.model_name)

    async def _make_room(self, schemas: list[dict]) -> None:
        """Before every request: the cheap ways first, a summary only if needed."""
        conversation = self.conversation
        tools = self._count_tools(schemas)

        cleared = conversation.clear_old_results(tools)
        workspace = self.session.tool_registry.workspace
        if cleared:
            workspace.forget_instructions()
            self.trace.write("cleared", tokens=cleared)
        if conversation.fits(tools):
            return

        until = conversation.find_cut(tools)
        if until is not None:
            # About three characters are a token.
            max_chars = max(3_000, int(conversation.free(tools) * 0.2 * 3))
            log = conversation.log
            story = await self._summarise(
                build_summary_request(
                    log, conversation.summarised, until, conversation.limit() * 2
                )
            )
            plan = self.session.plan.show() if self.session.plan else ""
            text = write_summary(
                story, log, until, self.session.open_todos, max_chars, plan
            )
            conversation.add_summary(text, until)
            workspace.forget_instructions()
            self.trace.write("summary", text=text, by_model=bool(story))

        if not conversation.fits(tools):
            max_chars = conversation.shorten_results(tools)
            self.trace.write("shortened", max_chars=max_chars)

    async def _summarise(self, messages: list[dict]) -> str | None:
        """The model's summary, or None. It is tried again only if waiting can help."""
        limits = Limits()
        while True:
            turn = Turn()
            async for event in self.session.client.chat_completion(messages, stream=False):
                turn.read(event)
            if turn.usage:
                self.conversation.total_usage += turn.usage

            step = next_step(turn, limits)
            if isinstance(step, Finish):
                return step.outcome.answer
            if not (isinstance(step, AskAgain) and step.wait):
                return None
            await pause(step.wait)

    async def _ask(
        self, turn: Turn, schemas: list[dict]
    ) -> AsyncGenerator[AgentEvent, None]:
        """One request. Fills in `turn` and passes the text on while it arrives."""
        messages = self.conversation.messages()
        self.conversation.sending(self._count_tools(schemas))
        self.trace.write(
            "request",
            messages=len(messages),
            tokens=self.conversation.size(),
            limit=self.conversation.limit(),
        )
        started = monotonic()

        async for event in self.session.client.chat_completion(
            messages, tools=schemas or None
        ):
            turn.read(event)
            if event.type == StreamEventType.TEXT_DELTA and event.text_delta:
                yield AgentEvent.text_delta(event.text_delta.content)

        self.trace.write(
            "reply",
            stop=turn.stop,
            text=turn.text,
            calls=[{"name": c.name, "arguments": c.arguments} for c in turn.calls],
            finish_reason=turn.finish_reason,
            error=turn.error or None,
            usage=turn.usage.__dict__ if turn.usage else None,
            seconds=round(monotonic() - started, 2),
        )

    def _remember(self, turn: Turn) -> None:
        # Never a reply without content: the API would reject the next request. And
        # never calls that will not run: they would stay without an answer.
        finished = turn.stop in {Stop.DONE, Stop.TOOL_CALLS, Stop.CUT_OFF}
        calls = turn.calls if finished else []
        if turn.text or calls:
            self.conversation.add_assistant(
                turn.text,
                [
                    {
                        "id": call.call_id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments),
                        },
                    }
                    for call in calls
                ],
                finished,
            )
        if turn.usage:
            self.conversation.received(turn.usage)

    async def _run_tools(self, turn: Turn) -> AsyncGenerator[AgentEvent, None]:
        self.progress.start_turn()
        registry = self.session.tool_registry
        answered = interrupted = False

        for group in self._group(turn.calls):
            tasks = []
            for call in group:
                yield AgentEvent.tool_call_start(call.call_id, call.name, call.arguments)
                # One after the other: hooks and questions must not overlap.
                if answered and registry.may_change(
                    call.name, call.arguments, self.config.cwd
                ):
                    prepared = PreparedCall(
                        call.name, call.arguments, self.session.hook_system
                    ).refuse(TOO_EARLY)
                else:
                    prepared = await registry.prepare(
                        call.name,
                        call.arguments,
                        self.config.cwd,
                        self.session.hook_system,
                        self.session.approval_manager,
                    )
                tasks.append(self._run_one(prepared))

            tasks = [asyncio.create_task(task) for task in tasks]
            try:
                await asyncio.wait(tasks)
            except asyncio.CancelledError:
                interrupted = True
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            # What is done is done, also if the user pressed Ctrl+C meanwhile.
            finished = []
            for call, task in zip(group, tasks):
                if not task.cancelled():
                    self._record(turn, call, *task.result())
                    finished.append((call, task.result()[0]))
            if interrupted or len(finished) < len(group):
                raise asyncio.CancelledError
            for call, result in finished:
                answered = answered or result.from_user
                yield AgentEvent.tool_call_complete(call.call_id, call.name, result)

    def _group(self, calls: list[ToolCall]) -> list[list[ToolCall]]:
        """Neighbours that only read run together, everything else alone."""
        groups: list[list[ToolCall]] = []
        open_group = False
        for call in calls:
            together = self.session.tool_registry.runs_together(
                call.name, call.arguments, self.config.cwd
            )
            if together and open_group:
                groups[-1].append(call)
            else:
                groups.append([call])
            open_group = together
        return groups

    async def _run_one(self, prepared: PreparedCall) -> tuple[ToolResult, float]:
        started = monotonic()
        result = await self.session.tool_registry.run(prepared)
        return result, round(monotonic() - started, 2)

    def _record(
        self, turn: Turn, call: ToolCall, result: ToolResult, seconds: float
    ) -> None:
        if plan := result.metadata.get("approved_plan"):
            self.session.start_work(plan)
        notes = [self.progress.record(call.name, call.arguments, result)]
        if turn.stop is Stop.CUT_OFF and RAW_ARGUMENTS_KEY in call.arguments:
            notes.append(CUT_CALL_NOTE)
        self.conversation.add_result(
            call.call_id,
            "\n\n".join([result.to_model_output(), *filter(None, notes)]),
            result.success,
            result.full_output,
            result.from_user,
        )
        self.trace.write(
            "tool",
            name=call.name,
            success=result.success,
            output=result.to_model_output(),
            notes=[note for note in notes if note],
            seconds=seconds,
        )
