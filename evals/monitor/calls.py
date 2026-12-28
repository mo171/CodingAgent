"""The model calls of a trial, sorted into conversations. Only from gateway.jsonl.

The gateway sees all calls of all agents in one row. A conversation gets another name
there when its first messages change, for example after a summary, so what matters is
whether a call continues the messages of an earlier one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any

from evals.monitor.spans import DEFAULT, ERROR, WARNING, Span, make_id, parse_time, to_json

MAIN, SUBAGENT, CHECK, ASIDE, OTHER = "main", "sub-agent", "final check", "aside", "other"


@dataclass
class ToolCall:
    span_id: str
    name: str
    arguments: Any
    call_id: str
    start: int  # when the model had asked for it
    result: str | None = None
    result_seen: int = 0  # when the next request carried the result
    done: bool = False  # sent
    traced: bool = False  # found in a trace file
    ended: int = 0


@dataclass
class ModelCall:
    number: int  # its position among the calls of the file
    line: int
    thread: Thread
    start: int
    end: int
    text: str
    tools: list[ToolCall]
    error: str
    traced: bool = False  # found in a trace file

    @property
    def useful(self) -> bool:
        return bool(self.text or self.tools) and not self.error


@dataclass
class Thread:
    """One conversation: the main agent, a sub-agent, the final check, or something else."""

    key: str  # the name that the gateway gave it first
    role: str
    agent_id: str
    parent_id: str
    name: str
    start: int
    system: str
    first_user: str
    called_by: ToolCall | None = None
    calls: list[ModelCall] = field(default_factory=list)
    shown: set[str] = field(default_factory=set)  # messages that were sent as input
    body: set[str] = field(default_factory=set)  # messages after the first request
    after_summary: bool = False
    last: int = 0
    ended: int | None = None
    outcome: dict[str, Any] = field(default_factory=dict)
    closed: bool = False

    @property
    def last_text(self) -> str:
        return next((call.text for call in reversed(self.calls) if call.text), "")


def read_arguments(raw: Any) -> Any:
    """As an object, so that a password in it has a name. Broken ones stay as they are."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def get_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, list):  # parts, as some agents send them
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return content if isinstance(content, str) else ""


def get_usage(usage: dict[str, Any] | None) -> dict[str, int] | None:
    """Langfuse adds the parts up, so they must not overlap."""
    if not usage:
        return None
    prompt, reply = usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0
    cached = min(usage.get("cached_tokens") or 0, prompt)
    return {
        "input": prompt - cached,
        "input_cached_tokens": cached,
        "output": reply,
        # Not the total of the provider: some count tokens there that are in no part.
        "total": prompt + reply,
    }


class Calls:
    def __init__(self, key: str, root_id: str, place: str):
        self._key = key
        self.root = root_id
        self._place = place
        self.threads: list[Thread] = []
        self.calls: list[ModelCall] = []
        self.missing = 0  # messages that the gateway never wrote down
        self._messages: dict[str, dict[str, Any]] = {}
        self._tools: dict[str, list[dict[str, Any]]] = {}

    @property
    def main(self) -> Thread | None:
        return next((t for t in self.threads if t.role == MAIN), None)

    def read(self, line: int, entry: dict[str, Any]) -> Span | None:
        kind = entry.get("kind")
        if kind == "message":
            self._messages[entry["hash"]] = entry["message"]
        elif kind == "tools":
            self._tools[entry["hash"]] = entry["tools"] or []
        elif kind == "call":
            return self._read_call(line, entry)
        else:
            raise ValueError(f"unknown kind {kind!r}")
        return None

    def _read_call(self, line: int, entry: dict[str, Any]) -> Span:
        number = len(self.calls)
        start, end = parse_time(entry["started"]), parse_time(entry["ended"])
        hashes: list[str] = entry["messages"]
        thread = self._find_thread(entry, number, start)
        reply = entry.get("reply") or {}
        tools = [
            ToolCall(
                span_id=make_id(self._key, "tool", number, index),
                name=call.get("name") or "unknown tool",
                arguments=read_arguments(call.get("arguments")),
                call_id=call.get("id") or "",
                start=end,
            )
            for index, call in enumerate(reply.get("calls") or [])
        ]
        self._find_results(thread, hashes, start)
        call = ModelCall(
            number, line, thread, start, end, reply.get("text") or "", tools, entry.get("error") or ""
        )
        span = self._describe(call, entry, reply)
        thread.shown.update(hashes)
        thread.body.update(self._get_body(hashes))
        thread.calls.append(call)
        thread.last = max(thread.last, end)
        self.calls.append(call)
        return span

    # ── Which conversation ────────────────────────────────

    def _role(self, hash: str) -> str:
        return str(self._messages.get(hash, {}).get("role", ""))

    def _get_body(self, hashes: list[str]) -> set[str]:
        return {h for h in hashes if self._role(h) in ("assistant", "tool")}

    def _find_thread(self, entry: dict[str, Any], number: int, start: int) -> Thread:
        hashes = entry["messages"]
        body = self._get_body(hashes)
        system = next((h for h in hashes if self._role(h) in ("system", "developer")), "")
        known = [t for t in self.threads if t.role != ASIDE]
        if body:
            shared = [(len(body & t.body), i) for i, t in enumerate(known)]
            most, index = max(shared, default=(0, 0))
            if most:
                return known[index]
        for thread in reversed(known):
            if thread.after_summary and thread.system == system:
                thread.after_summary = False
                return thread
            if thread.key == entry["conversation"]:
                # The same first messages again are a new agent, unless the first one
                # has not got an answer yet.
                if body or not any(call.useful for call in thread.calls):
                    return thread
        thread = self._open_thread(entry, number, start, system, bool(body))
        self.threads.append(thread)
        return thread

    def _open_thread(
        self, entry: dict[str, Any], number: int, start: int, system: str, continued: bool
    ) -> Thread:
        users = [self._messages.get(h, {}) for h in entry["messages"] if self._role(h) == "user"]
        first_user = get_text(users[0]) if users else ""
        tools = {_tool_name(t) for t in self._tools.get(entry.get("tools") or "", [])}
        role, name, parent, called_by = OTHER, "another conversation", self.root, None
        agent_id = make_id(self._key, "agent", number)
        if not tools and not continued:
            # No tools: a summary of the history, or the title that some agents ask for.
            current = self._get_current()
            if current:
                current.after_summary = True
            role, name = ASIDE, "model call without tools"
            agent_id = current.agent_id if current else self.root
        elif self.main is None:
            role, name, agent_id, parent = MAIN, "agent", self.root, ""
        elif "withdraw_case" in tools:
            role, name = CHECK, "final check"
        elif called_by := self._find_caller(first_user):
            role, name, parent = SUBAGENT, f"agent of {called_by.name}", called_by.span_id
        return Thread(
            entry["conversation"], role, agent_id, parent, name, start, system, first_user, called_by
        )

    def _get_current(self) -> Thread | None:
        """Who asked last and has not ended."""
        active = [t for t in self.threads if t.role != ASIDE and t.ended is None]
        return max(active, key=lambda t: t.last, default=None)

    def _find_caller(self, request: str) -> ToolCall | None:
        """The open tool call whose words are in the first request of the new agent."""
        taken = {id(t.called_by) for t in self.threads if t.called_by}
        waiting = [
            tool
            for call in reversed(self.calls)
            for tool in call.tools
            if not tool.done and tool.result is None and id(tool) not in taken
        ]
        for tool in waiting:
            values = tool.arguments.values() if isinstance(tool.arguments, dict) else []
            if any(isinstance(v, str) and len(v) > 10 and v.strip() in request for v in values):
                return tool
        return next((tool for tool in waiting if tool.name.startswith("subagent_")), None)

    # ── What it was asked and what came back ──────────────

    def _find_results(self, thread: Thread, hashes: list[str], time: int) -> None:
        """The request after a tool call holds its result. For agents without a trace."""
        results = {
            m.get("tool_call_id"): get_text(m)
            for m in (self._messages.get(h, {}) for h in hashes if h not in thread.shown)
            if m.get("role") == "tool"
        }
        for call in reversed(thread.calls):
            for tool in call.tools:
                if tool.result is None and tool.call_id in results:
                    tool.result = results.pop(tool.call_id)
                    tool.result_seen = time

    def _describe(self, call: ModelCall, entry: dict[str, Any], reply: dict[str, Any]) -> Span:
        thread, hashes = call.thread, entry["messages"]
        new = [h for h in hashes if h not in thread.shown]
        self.missing += sum(h not in self._messages for h in new)
        # Its own words were the output of the call before.
        shown = [
            self._messages.get(h, {"missing": f"message {h} was not recorded"})
            for h in new
            if not (thread.calls and self._role(h) == "assistant")
        ]
        attempts = entry.get("attempts") or 1
        failed = bool(call.error)
        output: dict[str, Any] = {"text": call.text}
        if reply.get("reasoning"):
            output["reasoning"] = reply["reasoning"]
        if call.tools:
            output["calls"] = [{"name": t.name, "arguments": t.arguments} for t in call.tools]
        tools = self._tools.get(entry.get("tools") or "", [])
        metadata = {
            "messages": len(hashes),
            "messages_shown": len(shown),
            "messages_sha256": hashlib.sha256(to_json(hashes).encode()).hexdigest()[:16],
            "tools_offered": len(tools),
            "finish_reason": reply.get("finish_reason"),
            "http_status": entry.get("status"),
            "attempts": attempts,
            "waited_seconds": entry.get("waited") or 0,
            "error_kind": entry.get("error_kind"),
            "conversation": entry["conversation"],
        }
        name = "model call"
        if thread.role == ASIDE:
            name = "model call without tools"
        return Span(
            id=make_id(self._key, "call", call.number),
            parent=thread.agent_id,
            name=name,
            type="generation",
            start=call.start,
            end=call.end,
            input=shown,
            output=output,
            level=ERROR if failed else WARNING if attempts > 1 else DEFAULT,
            status=call.error or (f"{attempts} attempts" if attempts > 1 else ""),
            metadata={k: v for k, v in metadata.items() if v is not None},
            source=f"{self._place}/gateway.jsonl line {call.line}",
            model=entry.get("model") or "",
            parameters=entry.get("options") or None,
            usage=get_usage(entry.get("usage")),
            first_piece=entry.get("first_piece") or "",
        )


def _tool_name(tool: dict[str, Any]) -> str:
    return str((tool.get("function") or tool).get("name", ""))
