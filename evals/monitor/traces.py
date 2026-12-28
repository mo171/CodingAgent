"""The trace files of our own agent: exact tool calls, and how each agent ended.

A trace has no name for its conversation. It is matched by what the model said, which
stands in both files. Its times have no time zone, so that is found by the same match.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any

from evals.monitor.calls import ASIDE, Calls, ModelCall, Thread, ToolCall, get_usage
from evals.monitor.lines import Lines
from evals.monitor.spans import DEFAULT, ERROR, WARNING, Span, make_id, to_ns

logger = logging.getLogger(__name__)

SECOND = 1_000_000_000
QUARTER = 15 * 60 * SECOND  # time zones differ by whole quarters of an hour
FAILED_ENDS = {"failed", "cancelled"}


def read_naive(text: str) -> int:
    """The time of a trace as if it was UTC."""
    return to_ns(datetime.fromisoformat(text).replace(tzinfo=timezone.utc))


def get_level(status: str) -> str:
    if status in FAILED_ENDS:
        return ERROR
    return DEFAULT if status == "completed" else WARNING


def describe_tool(
    event: dict[str, Any], id: str, parent: str, arguments: Any, end: int, source: str
) -> Span:
    seconds = float(event.get("seconds") or 0)
    success = bool(event.get("success"))
    metadata: dict[str, Any] = {"success": success, "seconds": seconds, "time": "exact"}
    if event.get("notes"):
        metadata["notes"] = event["notes"]
    return Span(
        id=id,
        parent=parent,
        name=str(event.get("name")),
        type="tool",
        start=end - round(seconds * 1000) * 1_000_000,
        end=end,
        input=arguments,
        output=event.get("output"),
        level=DEFAULT if success else WARNING,
        status="" if success else "the tool reported a failure",
        metadata=metadata,
        source=source,
    )


def describe_reply(
    event: dict[str, Any], id: str, parent: str, shown: Any, start: int, end: int, source: str
) -> Span:
    """A model call as the trace knows it: without the messages that were sent."""
    error = str(event.get("error") or "")
    output: dict[str, Any] = {"text": event.get("text") or ""}
    if event.get("calls"):
        output["calls"] = event["calls"]
    return Span(
        id=id,
        parent=parent,
        name="model call",
        type="generation",
        start=start,
        end=end,
        input=shown,
        output=output,
        level=ERROR if error else DEFAULT,
        status=error,
        metadata={
            "stop": event.get("stop"),
            "finish_reason": event.get("finish_reason"),
            "from": "the trace file, which does not hold the whole request",
        },
        source=source,
        model=event.get("model") or "",
        usage=get_usage(event.get("usage")),
    )


class TraceFile:
    def __init__(self, file: Path, key: str, place: str):
        self.lines = Lines(file)
        self.thread: Thread | None = None
        self.checked: dict[str, Any] | None = None  # the last result of a final check
        self._key = key
        self._place = f"{place}/traces/{file.name}"
        self._events: deque[tuple[int, dict[str, Any]]] = deque()
        self._offset: int | None = None
        self._call: ModelCall | None = None
        self._message = ""
        self._requested = 0

    def read(self, calls: Calls, others: list[TraceFile], final: bool) -> list[Span]:
        self._events.extend(self.lines.read(final))
        taken = {id(other.thread) for other in others if other is not self and other.thread}
        found = []
        while self._events:
            number, event = self._events[0]
            try:
                if event.get("event") == "reply" and (event.get("text") or event.get("calls")):
                    self._call = self._match(event, calls, taken, final)
                    if self._call is None and not final:
                        break  # the gateway writes it down in a moment
                self._events.popleft()
                span = self._handle(number, event, calls)
            except (KeyError, ValueError, TypeError, AttributeError) as error:
                if self._events and self._events[0][0] == number:
                    self._events.popleft()
                self.lines.broken += 1
                logger.error(
                    f"{self._place} line {number} has another format than expected: "
                    f"{type(error).__name__}: {error}"
                )
                continue
            if span:
                found.append(span)
        return found

    # ── Which call of the gateway is it ───────────────────

    def _match(
        self, event: dict[str, Any], calls: Calls, taken: set[int], final: bool
    ) -> ModelCall | None:
        threads = [self.thread] if self.thread else self._get_candidates(calls, taken)
        names = [call.get("name") for call in event.get("calls") or []]
        text = (event.get("text") or "").strip()
        open_calls = [call for t in threads for call in t.calls if not call.traced]
        alike = [call for call in open_calls if [tool.name for tool in call.tools] == names]
        exact = [call for call in alike if call.text.strip() == text]
        # At the end a small difference in the text is better than no match.
        found = next(iter(exact or (alike if final and names else [])), None)
        if found is None:
            return None
        found.traced = True
        self.thread = found.thread
        if self._offset is None:
            self._offset = round((read_naive(event["time"]) - found.end) / QUARTER) * QUARTER
        return found

    def _get_candidates(self, calls: Calls, taken: set[int]) -> list[Thread]:
        free = [t for t in calls.threads if t.role != ASIDE and id(t) not in taken]
        message = self._message.strip()
        return [t for t in free if message and message in t.first_user] or free

    def _time(self, event: dict[str, Any]) -> int:
        return read_naive(event["time"]) - (self._offset or 0)

    # ── What it says ──────────────────────────────────────

    def _handle(self, number: int, event: dict[str, Any], calls: Calls) -> Span | None:
        kind = event.get("event")
        source = f"{self._place} line {number}"
        if kind == "run":
            self._message = event.get("message") or ""
            if self.thread:  # the final check is asked a second time
                self.thread.ended = None
        elif kind == "request":
            self._requested = self._time(event)
        elif kind == "reply" and self._call is None and (event.get("text") or event.get("calls")):
            logger.warning(f"{source}: the gateway has no such model call")
            agent = self.thread.agent_id if self.thread else calls.root
            id, end = make_id(self._key, "trace", self.lines.file.name, number), self._time(event)
            return describe_reply(event, id, agent, None, self._requested or end, end, source)
        elif kind == "tool":
            return self._handle_tool(number, event, calls, source)
        elif kind == "check":
            self.checked = event
        elif kind == "end" and self.thread:
            self.thread.ended = self._time(event)
            self.thread.outcome = event
        return None

    def _handle_tool(
        self, number: int, event: dict[str, Any], calls: Calls, source: str
    ) -> Span | None:
        end = self._time(event)
        asked = self._call.tools if self._call else []
        tool: ToolCall | None = next(
            (t for t in asked if t.name == event.get("name") and not t.traced), None
        )
        agent = self.thread.agent_id if self.thread else calls.root
        if self.thread:
            self.thread.last = max(self.thread.last, end)
        if tool is None:
            id = make_id(self._key, "trace", self.lines.file.name, number)
            return describe_tool(event, id, agent, None, end, source)
        tool.traced = True
        if tool.done:
            return None  # it was already sent with an estimated time
        tool.done = True
        tool.ended = end
        return describe_tool(event, tool.span_id, agent, tool.arguments, end, source)
