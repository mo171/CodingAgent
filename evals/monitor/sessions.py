"""Normal sessions of the agent, from its trace files alone.

A trace does not say in which project it was made, and all projects may share one folder.
So the user names folder and project, and only sessions that begin afterwards are read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path
from typing import Any

from evals.monitor.clock import Clock
from evals.monitor.lines import Lines
from evals.monitor.spans import ERROR, About, Span, make_id, make_trace_id, to_ns
from evals.monitor.traces import describe_reply, describe_tool, get_level
from evals.monitor.trial import GIVE_UP, SETTLE

logger = logging.getLogger(__name__)

# How the harness begins the requests of the agents that it starts itself.
SUBAGENT_TEXT = "You are a specialized sub-agent"
CHECK_TEXT = "Somebody else changed this project for the request below"
PARENT_GRACE = 30


@dataclass
class Tool:
    span_id: str
    name: str
    arguments: Any
    start: int
    done: bool = False
    taken: bool = False  # a sub-agent belongs to it


@dataclass
class AgentRun:
    """One agent, from its request to its end."""

    about: About
    key: str
    agent_id: str
    parent_id: str | None
    name: str
    request: str
    model: str
    start: int
    place: str
    parent: AgentRun | None = None
    is_check: bool = False
    shown: list[Any] = field(default_factory=list)  # what is new since the last reply
    tools: list[Tool] = field(default_factory=list)
    replies: int = 0
    requested: int = 0
    last: int = 0
    text: str = ""
    checked: dict[str, Any] = field(default_factory=dict)
    end: dict[str, Any] | None = None
    ended_seen: float | None = None
    closed: bool = False

    def handle(self, number: int, event: dict[str, Any], time: int) -> Span | None:
        kind = event.get("event")
        source = f"{self.place} line {number}"
        self.last = max(self.last, time)
        if kind == "request":
            self.requested = time
        elif kind == "reply":
            return self._reply(event, time, source)
        elif kind == "tool":
            return self._tool(event, time, source)
        elif kind in ("again", "ended") and event.get("note"):
            self.shown.append({"role": "user", "content": event["note"]})
        elif kind == "summary":
            self.shown.append({"role": "user", "content": event.get("text")})
        elif kind == "check":
            self.checked = event
        elif kind == "end":
            self.end = event
        return None

    def _reply(self, event: dict[str, Any], time: int, source: str) -> Span:
        id = make_id(self.key, "call", self.replies)
        for index, call in enumerate(event.get("calls") or []):
            tool_id = make_id(self.key, "tool", self.replies, index)
            self.tools.append(Tool(tool_id, call.get("name"), call.get("arguments"), time))
        self.replies += 1
        self.text = event.get("text") or self.text
        shown, self.shown = self.shown, []
        event = {"model": self.model, **event}
        return describe_reply(event, id, self.agent_id, shown, self.requested or time, time, source)

    def _tool(self, event: dict[str, Any], time: int, source: str) -> Span:
        self.shown.append({"role": "tool", "content": event.get("output")})
        tool = next((t for t in self.tools if t.name == event.get("name") and not t.done), None)
        if tool is None:
            logger.warning(f"{source}: a tool that no reply asked for")
            id = make_id(self.key, "tool without call", source)
            return describe_tool(event, id, self.agent_id, None, time, source)
        tool.done = True
        return describe_tool(event, tool.span_id, self.agent_id, tool.arguments, time, source)

    def close(self) -> Span:
        self.closed = True
        status = str((self.end or {}).get("status") or "")
        metadata: dict[str, Any] = {"end": status or "not recorded", "model_calls": self.replies}
        checks = (self.end or {}).get("checks")
        if checks:
            metadata["checks"] = checks
        if self.is_check and self.parent and self.parent.checked:
            metadata["cases"] = self.parent.checked.get("cases")
            metadata["withdrawn"] = self.parent.checked.get("withdrawn")
        reason = str((self.end or {}).get("reason") or "")
        return Span(
            id=self.agent_id,
            parent=self.parent_id,
            name=self.name,
            type="agent",
            start=self.start,
            end=self.last,
            input=self.request,
            output=(self.end or {}).get("answer") or self.text,
            level=get_level(status) if status else ERROR,
            status=reason if status else "It broke off without an end",
            metadata=metadata,
            source=self.place,
        )


class SessionFile:
    def __init__(self, file: Path):
        self.lines = Lines(file)
        self.name = file.stem
        self.events: list[tuple[int, dict[str, Any]]] = []
        self.runs: list[AgentRun] = []
        self.given_up = False
        self.first_seen: float | None = None

    @property
    def current(self) -> AgentRun | None:
        return self.runs[-1] if self.runs else None


class SessionFolder:
    """All followed sessions of a folder. `known` are the files of an earlier start."""

    def __init__(
        self,
        folder: Path,
        project: str,
        clock: Clock,
        known: list[str] | None = None,
        old_ones: bool = False,
        give_up: float = GIVE_UP,
    ):
        self.folder = folder
        self.project = project
        self._clock = clock
        self._give_up = give_up
        here = {file.name for file in folder.glob("*.jsonl")}
        self._left_out = set() if old_ones else here - set(known or [])
        self._files: dict[str, SessionFile] = {}

    def get_open(self) -> list[str]:
        """What has to be followed again after a restart."""
        return sorted(
            name
            for name, file in self._files.items()
            if not file.given_up and (not file.runs or not all(run.closed for run in file.runs))
        )

    def is_closing(self) -> bool:
        """Something has ended and is closed in a moment."""
        runs = [run for file in self._files.values() for run in file.runs]
        return any(run.ended_seen is not None and not run.closed for run in runs)

    def read(self) -> list[tuple[About, list[Span]]]:
        now = self._clock.now()
        found: list[tuple[About, list[Span]]] = []
        for path in sorted(self.folder.glob("*.jsonl")):
            if path.name in self._left_out:
                continue
            file = self._files.setdefault(path.name, SessionFile(path))
            if file.first_seen is None:
                file.first_seen = now
            file.events += file.lines.read()
            if not file.given_up:
                found += self._handle(file, now)
        for file in self._files.values():
            for run in file.runs:
                if self._is_over(run, file, now):
                    found.append((run.about, [run.close()]))
        return found

    def _handle(self, file: SessionFile, now: float) -> list[tuple[About, list[Span]]]:
        found = []
        while file.events:
            number, event = file.events[0]
            # Written by this computer, so its time zone is the one of this computer.
            time = to_ns(datetime.fromisoformat(event["time"]).astimezone())
            if event.get("event") == "run" and not self._begin(file, event, time, now):
                break
            file.events.pop(0)
            run = file.current
            if run is None:
                logger.warning(f"{file.name} line {number}: nothing was asked before this")
                continue
            span = run.handle(number, event, time)
            if span:
                found.append((run.about, [span]))
        return found

    def _begin(self, file: SessionFile, event: dict[str, Any], time: int, now: float) -> bool:
        """False if it cannot be said yet to which session it belongs."""
        message = event.get("message") or ""
        model = event.get("model") or ""
        place = f"traces/{file.name}.jsonl"
        shown = [{"role": "user", "content": message}]
        current = file.current
        if current and current.is_check:  # asked a second time
            current.shown += shown
            current.end = None
            return True
        is_check = message.startswith(CHECK_TEXT)
        if message.startswith(SUBAGENT_TEXT) or is_check:
            parent, tool = self._find_parent(message, is_check, time)
            if parent is None:
                if now - (file.first_seen or now) > PARENT_GRACE:
                    file.given_up = True
                    logger.warning(
                        f"{file.name} is the work of a sub-agent of a session that is not followed. "
                        "It is not sent"
                    )
                return False
            name = "final check" if tool is None else f"agent of {tool.name}"
            if tool:
                tool.taken = True
            key = make_id(parent.key, "agent", file.name)
            parent_id = tool.span_id if tool else parent.agent_id
            run = AgentRun(
                parent.about, key, make_id(key, "root"), parent_id, name, message, model, time,
                place, parent, is_check, shown,
            )  # fmt: skip
        else:
            key = make_id("session", file.name, len(file.runs), length=32)
            root = make_id(key, "root")
            about = About(
                trace_id=make_trace_id(key),
                name="session",
                session=file.name,
                environment="interactive",
                root=root,
                tags=[self.project, "session"],
                metadata={"project": self.project, "model": model, "request": str(len(file.runs) + 1)},
            )
            run = AgentRun(about, key, root, None, "agent", message, model, time, place, shown=shown)
        run.last = time
        file.runs.append(run)
        return True

    def _find_parent(
        self, message: str, is_check: bool, time: int
    ) -> tuple[AgentRun | None, Tool | None]:
        """By what it was asked, because no file names another one."""
        for file in reversed(self._files.values()):
            for run in reversed(file.runs):
                if run.start > time or run.is_check:
                    continue
                if is_check:
                    if run.parent is None and run.request.strip() in message:
                        return run, None
                    continue
                for tool in run.tools:
                    if tool.taken or not str(tool.name).startswith("subagent_"):
                        continue
                    goal = (tool.arguments or {}).get("goal") if isinstance(tool.arguments, dict) else ""
                    if goal and goal in message:
                        return run, tool
        return None, None

    def _is_over(self, run: AgentRun, file: SessionFile, now: float) -> bool:
        if run.closed:
            return False
        ended = run.end is not None
        if run.is_check:
            ended = run.parent is not None and run.parent.end is not None
        if run is not file.current:  # the next request has begun
            ended = True
        if ended:
            run.ended_seen = now if run.ended_seen is None else run.ended_seen
            return now - run.ended_seen >= SETTLE
        return now - run.last / 1e9 > self._give_up
