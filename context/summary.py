"""The text that stands for the start of a long conversation.

The model writes the story. What the harness knows for sure (files, commands, to-dos,
earlier requests) it adds itself: a summary can forget these, a list cannot.
"""

from __future__ import annotations
import json
from typing import Any, Iterable

from context.conversation import Entry, Kind
from prompts.system import get_compression_prompt
from utils.text import truncate_middle

READ_TOOLS = {"read_file"}
WRITE_TOOLS = {"edit", "write_file"}
SHOWN_FILES = 30
SHOWN_STEPS = 15
SHOWN_REQUESTS = 5
SHOWN_ANSWERS = 10

HEADER = (
    "[Harness] The conversation became too long. This stands for its start. What is "
    "listed as done is done: do not repeat it. Go on with what is left."
)
NO_SUMMARY = "No summary could be written. These were the last steps:"


def build_summary_request(
    log: tuple[Entry, ...], start: int, until: int, max_chars: int
) -> list[dict[str, Any]]:
    """Ask for a summary of log[start:until], and of the summary before it."""
    parts = []
    for entry in log[:until]:
        if entry.kind is Kind.SUMMARY and entry.until == start:
            parts.append(f"Summary of what came before:\n{entry.content}")
    for entry in log[start:until]:
        if entry.kind is Kind.USER:
            parts.append(f"User:\n{truncate_middle(entry.content, 8_000)}")
        elif entry.kind is Kind.ASSISTANT:
            if entry.content:
                parts.append(f"Assistant:\n{truncate_middle(entry.content, 3_000)}")
            for name, arguments in _calls(entry):
                parts.append(f"Assistant called {name}({truncate_middle(arguments, 500)})")
        elif entry.kind is Kind.RESULT:
            parts.append(f"Result:\n{truncate_middle(entry.content, 2_000)}")

    text = truncate_middle("\n\n---\n\n".join(parts), max_chars)
    return [
        {"role": "system", "content": get_compression_prompt()},
        {"role": "user", "content": f"The conversation so far:\n\n{text}"},
    ]


def write_summary(
    story: str | None,
    log: tuple[Entry, ...],
    until: int,
    todos: Iterable[str],
    max_chars: int,
    plan: str = "",
) -> str:
    """The whole text. Without a story from the model, the last steps take its place."""
    if not story:
        story = f"{NO_SUMMARY}\n{_describe_steps(log[:until])}"
    requests = [i for i, entry in enumerate(log) if entry.kind is Kind.USER]
    # The current one is always shown in full.
    earlier = [log[i].content for i in requests[:-1] if i < until]
    facts = _describe_facts(log[:until], earlier, todos)
    # On their own, so that long lists cannot push them out.
    answers = truncate_middle(_describe_answers(log[:until]), max_chars // 3)
    if plan:
        plan = truncate_middle(f"The plan the user approved:\n{plan}", max_chars // 3)
    parts = [
        HEADER,
        truncate_middle(story, max_chars * 2 // 3 - len(answers) - len(plan)),
        plan,
        answers,
        truncate_middle(facts, max_chars // 3),
    ]
    return "\n\n".join(part for part in parts if part).strip()


def _calls(entry: Entry) -> list[tuple[str, str]]:
    return [
        (call["function"].get("name") or "?", call["function"].get("arguments") or "{}")
        for call in entry.calls
    ]


def _get_steps(log: tuple[Entry, ...]) -> list[tuple[str, str, bool]]:
    """Every tool call that was finished: name, arguments, and whether it worked."""
    steps = []
    open_calls: dict[str, tuple[str, str]] = {}
    for entry in log:
        if entry.kind is Kind.ASSISTANT:
            ids = [call["id"] for call in entry.calls]
            open_calls = dict(zip(ids, _calls(entry)))
        elif entry.kind is Kind.RESULT and entry.call_id in open_calls:
            steps.append((*open_calls.pop(entry.call_id), entry.success))
    return steps


def _describe_answers(log: tuple[Entry, ...]) -> str:
    lines = []
    asked: dict[str, str] = {}
    for entry in log:
        if entry.kind is Kind.ASSISTANT:
            asked = {call["id"]: call["function"]["arguments"] for call in entry.calls}
        elif entry.from_user and entry.call_id in asked:
            question = json.loads(asked[entry.call_id]).get("question", "About the plan:")
            question, answer = (truncate_middle(t, 300) for t in (question, entry.content))
            lines.append(f"- {question} {answer}")
    if not lines:
        return ""
    return "Questions the user answered:\n" + "\n".join(lines[-SHOWN_ANSWERS:])


def _describe_steps(log: tuple[Entry, ...]) -> str:
    lines = [
        f"- {name}({truncate_middle(arguments, 200)}): {'ok' if success else 'failed'}"
        for name, arguments, success in _get_steps(log)[-SHOWN_STEPS:]
    ]
    return "\n".join(lines) or "- none"


def _describe_facts(
    log: tuple[Entry, ...], requests: list[str], todos: Iterable[str]
) -> str:
    read: dict[str, None] = {}
    changed: dict[str, None] = {}
    command = None
    for name, arguments, success in _get_steps(log):
        try:
            values = json.loads(arguments)
        except ValueError:
            continue
        if name == "shell":
            command = f"{values.get('command')} ({'ok' if success else 'failed'})"
        path = values.get("path")
        if not success or not isinstance(path, str):
            continue
        files = read if name in READ_TOOLS else changed if name in WRITE_TOOLS else None
        if files is not None:
            files.pop(path, None)  # the latest come last
            files[path] = None

    sections = {
        "Earlier requests of the user": [
            truncate_middle(request, 500) for request in requests[-SHOWN_REQUESTS:]
        ],
        "Files changed": list(changed)[-SHOWN_FILES:],
        "Files read": [f for f in read if f not in changed][-SHOWN_FILES:],
        "Last command": [truncate_middle(command, 500)] if command else [],
        "Open to-dos": list(todos),
    }
    return "\n\n".join(
        f"{title}:\n" + "\n".join(f"- {item}" for item in items)
        for title, items in sections.items()
        if items
    )
