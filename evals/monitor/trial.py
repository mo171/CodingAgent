"""The folder of one trial, read while it grows, as a tree of steps."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

from evals import suite
from evals.monitor.calls import CHECK, MAIN, OTHER, SUBAGENT, Calls, Thread, ToolCall
from evals.monitor.clock import Clock
from evals.monitor.lines import Lines, read_json
from evals.monitor.settings import ROOT
from evals.monitor.spans import (
    DEFAULT,
    ERROR,
    WARNING,
    About,
    Experiment,
    Span,
    get_root_id,
    get_trace_id,
    make_id,
    parse_time,
)
from evals.monitor.traces import TraceFile, get_level

logger = logging.getLogger(__name__)

NEEDED = "run trial_id task number dataset project harness model started held_back".split()
# Files are copied with a small delay, so an agent is closed a little after its end.
SETTLE = 3
# So long after the first result without a trace file we believe that there will be none.
TRACE_GRACE = 10
GIVE_UP = 30 * 60
JUDGED, INFRASTRUCTURE = "judged", "infrastructure"


class BadMeta(Exception):
    pass


@dataclass(frozen=True)
class Link:
    """Where the task is in Langfuse."""

    dataset_id: str
    item_id: str
    expected: Any = None


def get_place(folder: Path) -> str:
    try:
        return folder.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return "/".join(folder.parts[-2:])


def check_meta(meta: dict[str, Any]) -> None:
    missing = [name for name in NEEDED if name not in meta]
    if missing:
        raise BadMeta(f"meta.json says nothing about {', '.join(missing)}")


def is_held_back(meta: dict[str, Any]) -> bool:
    """One sign is enough. If they contradict each other, it stays here."""
    task = str(meta["task"])
    return (
        meta["held_back"] is not False
        or meta["dataset"] == suite.HELDBACK
        or suite.is_hidden(task)
        or (ROOT / "evals" / "tasks.heldback" / task).exists()
    )


def read_outcome(folder: Path) -> dict[str, Any] | None:
    """The last file of a trial. Without it the trial goes on, or was broken off."""
    return read_json(folder / "outcome.json")


def make_about(meta: dict[str, Any], link: Link | None) -> About:
    version = str(meta.get("suite_version") or "")
    draft = bool(meta.get("draft"))
    shared = {
        "run": meta["run"],
        "agent": meta.get("agent") or "not stated",
        "harness": meta["harness"],
        "model": meta["model"],
        "suite_version": version or "none",
        "trial_number": str(meta["number"]),
        "draft": "yes" if draft else "no",
    }
    experiment = None
    if link:
        dataset = meta["dataset"]
        experiment = Experiment(
            id=make_id("experiment", dataset, shared, length=32),
            name=f"{meta['run']} {shared['agent']} {meta['harness']} {meta['model']} {dataset} trial {meta['number']}",
            dataset_id=link.dataset_id,
            item_id=link.item_id,
            metadata=shared,
            expected=link.expected,
            description=f"Trial {meta['number']} of each task of {dataset}",
        )
    tags = [meta["project"], meta["dataset"] or "no dataset", f"harness {meta['harness']}"]
    return About(
        trace_id=get_trace_id(meta),
        name=str(meta["task"]),
        session=str(meta["run"]),
        environment="evals-draft" if draft else "evals",
        root=get_root_id(meta),
        release=str(meta["harness"]),
        version=version,
        tags=tags + (["draft"] if draft else []),
        metadata=shared
        | {name: meta[name] for name in ("task", "project", "scenario", "kind") if meta.get(name)}
        | {"trial": meta["trial_id"]},
        experiment=experiment,
    )


def close_abandoned(meta: dict[str, Any]) -> Span:
    """For a trace whose folder now holds another attempt: only its end can still be sent."""
    start = _parse(meta["started"]) or 0
    span = Span(get_root_id(meta), None, "agent", "agent", start, start, level=ERROR, counts=False)
    span.status = "Broken off. The trial was started again"
    span.metadata = {"end": "not recorded"}
    return span


def _parse(text: Any) -> int | None:
    try:
        return parse_time(str(text))
    except ValueError:
        return None


class TrialView:
    def __init__(self, folder: Path, meta: dict[str, Any], clock: Clock, give_up: float = GIVE_UP):
        self.folder = folder
        self.meta = meta
        self.root = get_root_id(meta)
        self.over = False
        self.repeated = False  # a newer folder holds the same task and number
        self.outcome: dict[str, Any] | None = None
        self._clock = clock
        self._give_up = give_up
        self._place = get_place(folder)
        key = get_trace_id(meta)
        self._key = key
        self._gateway = Lines(folder / "gateway.jsonl")
        self._calls = Calls(key, self.root, self._place)
        self._traces: dict[str, TraceFile] = {}
        self._first_result: float | None = None
        self._closing: dict[str, float] = {}
        self._estimated = 0
        self._bad_lines = 0

    def read(self) -> list[Span]:
        """The steps that ended since the last time."""
        # Looked for first: whatever was written before it is read below.
        self.outcome = read_outcome(self.folder)
        final = self.outcome is not None or self.repeated or self._is_idle()
        spans = self._read_gateway(final)
        spans += self._read_traces(final)
        spans += self._estimate_tools(final)
        spans += self._close_agents(final)
        self.over = final
        return spans

    def _is_idle(self) -> bool:
        times = []
        for file in [self.folder, *self.folder.rglob("*")]:
            try:
                times.append(file.stat().st_mtime)
            except OSError:
                continue  # it was replaced just now
        return bool(times) and self._clock.now() - max(times) > self._give_up

    def _read_gateway(self, final: bool) -> list[Span]:
        spans = []
        for number, entry in self._gateway.read(final):
            try:
                span = self._calls.read(number, entry)
            except (KeyError, ValueError, TypeError, AttributeError) as error:
                self._bad_lines += 1
                logger.error(
                    f"{self._place}/gateway.jsonl line {number} has another format than expected: "
                    f"{type(error).__name__}: {error}"
                )
                continue
            if span:
                spans.append(span)
        return spans

    def _read_traces(self, final: bool) -> list[Span]:
        for file in sorted((self.folder / "traces").glob("*.jsonl")):
            if file.name not in self._traces:
                self._traces[file.name] = TraceFile(file, self._key, self._place)
        files = list(self._traces.values())
        return [span for file in files for span in file.read(self._calls, files, final)]

    # ── Tool calls of agents that write no trace ──────────

    def _estimate_tools(self, final: bool) -> list[Span]:
        open_tools = [
            (call, tool) for call in self._calls.calls for tool in call.tools if not tool.done
        ]
        if not final:
            open_tools = [(c, t) for c, t in open_tools if t.result is not None]
            if not open_tools or self._traces:
                return []
            now = self._clock.now()
            if self._first_result is None:
                self._first_result = now
            if now - self._first_result < TRACE_GRACE:
                return []
        spans = []
        for call, tool in open_tools:
            tool.done = True
            self._estimated += 1
            spans.append(self._describe_estimate(call.thread, tool, call.line))
        return spans

    def _describe_estimate(self, thread: Thread, tool: ToolCall, line: int) -> Span:
        known = tool.result is not None
        tool.ended = tool.result_seen if known else max(tool.start, thread.last)
        return Span(
            id=tool.span_id,
            parent=thread.agent_id,
            name=tool.name,
            type="tool",
            start=tool.start,
            end=tool.ended,
            input=tool.arguments,
            output=tool.result,
            level=DEFAULT if known else ERROR,
            status="" if known else "No result was recorded before the end",
            metadata={
                "time": "estimated: from the reply that asked for it to the next request",
                "success": "unknown",
            },
            source=f"{self._place}/gateway.jsonl line {line}",
        )

    # ── The agents ────────────────────────────────────────

    def _close_agents(self, final: bool) -> list[Span]:
        main = self._calls.main
        now = self._clock.now()
        spans = []
        for thread in self._calls.threads:
            if thread.closed or thread.role not in (SUBAGENT, CHECK, OTHER):
                continue
            if thread.role == SUBAGENT:
                ended = thread.ended is not None or (thread.called_by and thread.called_by.done)
            else:
                ended = main is not None and main.ended is not None
            if final or (ended and self._has_settled(thread.agent_id, now)):
                thread.closed = True
                spans.append(self._describe_agent(thread))
        if final:
            # Not before: only the outcome says whether this is a result of the agent.
            spans.append(self._describe_root(main))
        return spans

    def _has_settled(self, agent_id: str, now: float) -> bool:
        return now - self._closing.setdefault(agent_id, now) >= SETTLE

    def _describe_agent(self, thread: Thread) -> Span:
        status = str(thread.outcome.get("status") or "")
        reason = str(thread.outcome.get("reason") or "")
        # If there are traces at all, that of the main agent is one of them.
        has_trace = bool(self._traces) and (
            thread.role == MAIN or any(f.thread is thread for f in self._traces.values())
        )
        called_by = thread.called_by
        if status:
            level = get_level(status)
        else:
            level = ERROR if has_trace else DEFAULT
            reason = "It ended without saying how" if has_trace else ""
        ends = [thread.last, thread.ended or 0]
        metadata: dict[str, Any] = {
            "role": thread.role,
            "end": status or "not recorded",
            "model_calls": len(thread.calls),
        }
        if thread.role == CHECK:
            metadata |= self._get_check()
        if thread.role == OTHER:
            level = WARNING
            reason = "The monitor does not know what this agent is for"
        if called_by and called_by.ended and not thread.ended:
            ends = [min(max(thread.last, thread.start), called_by.ended)]
        return Span(
            id=thread.agent_id,
            parent=thread.parent_id or None,
            name=thread.name,
            type="agent",
            start=thread.start,
            end=max(ends),
            input=thread.first_user,
            output=thread.outcome.get("answer") or thread.last_text,
            level=level,
            status=reason,
            metadata=metadata,
            source=f"{self._place}/gateway.jsonl",
        )

    def _get_check(self) -> dict[str, Any]:
        found = [file.checked for file in self._traces.values() if file.checked]
        if not found:
            return {}
        checked = found[-1]
        cases = checked.get("cases") or {}
        return {
            "cases": cases,
            "cases_that_hold": f"{sum(bool(v) for v in cases.values())} of {len(cases)}",
            "withdrawn": checked.get("withdrawn"),
            "problem": checked.get("problem") or "none",
        }

    def _describe_root(self, main: Thread | None) -> Span:
        if main:
            span = self._describe_agent(main)
        else:
            span = Span(self.root, None, "agent", "agent", 0, 0, level=ERROR)
            span.status = "No model call was recorded"
        started = _parse(self.meta["started"])
        if started is None:
            logger.warning(f"{self._place}: meta.json has no clear start: {self.meta['started']!r}")
        # Of a trial without anything, at least the time of its folder.
        fallback = round((self.folder / "meta.json").stat().st_mtime) * 1_000_000_000
        span.start = min(filter(None, [started, main.start if main else None]), default=fallback)
        span.end = max(span.end, span.start)
        span.input = {"prompt": span.input}
        self._judge_root(span)
        problems = {
            "lines_that_cannot_be_read": self._bad_lines
            + self._gateway.broken
            + sum(file.lines.broken for file in self._traces.values()),
            "messages_not_recorded": self._calls.missing,
            "tool_calls_with_estimated_time": self._estimated,
        }
        span.metadata |= {name: count for name, count in problems.items() if count}
        span.metadata |= {"model_calls": len(self._calls.calls)}
        checks = (main.outcome if main else {}).get("checks")
        if checks:
            span.metadata["checks"] = checks
        span.source = self._place
        return span

    def _judge_root(self, span: Span) -> None:
        """Only a judged trial is a result. The others stay visible, but do not count."""
        outcome = self.outcome or {}
        name = outcome.get("outcome")
        if name == JUDGED:
            solved = {True: "yes", False: "no"}.get(outcome.get("solved"), "not stated")
            span.metadata["solved"] = solved
            return
        span.counts = False
        span.level = ERROR
        if name == INFRASTRUCTURE:
            span.status = f"{outcome.get('kind')}: {outcome.get('error') or 'no details'}"
            span.tags = [INFRASTRUCTURE]
        elif self.outcome is not None:
            span.status = f"The monitor does not know the outcome {name!r}"
            logger.error(f"{self._place}: {span.status}")
        elif self.repeated:
            span.status = "Broken off. The trial was started again in another folder"
        else:
            span.status = f"Broken off: nothing was written for {self._give_up / 60:.0f} minutes"
