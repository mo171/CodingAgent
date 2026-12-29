"""How the agent worked, read from the traces of a trial. These facts explain a score and
never decide one: an unusual order can be right.

None means that the question does not apply, for example because nothing was edited.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

from evals.run_tasks import CONTAINER_TOOLS

EDITS = {"edit", "write_file"}
LOOKS = {"read_file", "grep", "code_outline"}
HELPER = "subagent_"
# How the check before "done" begins its request to its own agent.
CHECKER = "Somebody else changed this project for the request below"
# A program at the start of a command, and not only its name somewhere.
RUNS = re.compile(
    r"(?:^|[;&|(\n])\s*(?:\w+=\S*\s+)*(?:timeout\s+\S+\s+)?(?:[\w./~-]*/)?"
    r"(?:python[\d.]*|pytest|node|npm|npx|(?:ba)?sh\s+\S+\.sh)(?![\w/.-])"
    r"(?!\s+(?:-m\s+pip|install|ci)\b)"
)
SEARCHES = re.compile(r"\b(grep|rg)\b")
# Not the work itself.
ASIDE = ("ANSWER.md", "REPORT.md", "/scratch/", "/tmp/")
CHANGED = re.compile(r"^(?:diff --git a/.+? b/|\+\+\+ b/)(.+?)\s*$", re.MULTILINE)
DEFINED = re.compile(r"\b(?:def|class|function)\s+(\w+)")


@dataclass
class Call:
    tool: str
    arguments: dict[str, Any]
    success: bool
    output: str
    reply: int  # those of one reply were asked for together

    @property
    def path(self) -> str:
        return str(self.arguments.get("path") or "").replace("\\", "/")

    @property
    def is_edit(self) -> bool:
        aside = any(part in self.path for part in ASIDE)
        return self.tool in EDITS and self.success and not aside

    @property
    def runs_code(self) -> bool:
        return self.tool == "shell" and bool(RUNS.search(self.command))

    @property
    def searches(self) -> bool:
        return self.tool == "grep" or bool(SEARCHES.search(self.command))

    @property
    def command(self) -> str:
        return str(self.arguments.get("command") or "")

    @property
    def words(self) -> str:
        return json.dumps(self.arguments, ensure_ascii=False)


def find_changed(patch: str) -> set[str]:
    """Deleted and binary files only have the line of git, and a patch of diff has none."""
    return set(CHANGED.findall(patch))


def _read(file: Path) -> list[dict[str, Any]]:
    """A trial that was stopped can leave half a line at the end."""
    events = []
    lines = file.read_text("utf-8").splitlines()
    for number, line in enumerate(lines, 1):
        try:
            events.append(json.loads(line))
        except ValueError:
            if number < len(lines):
                raise
    return events


def _get_calls(events: list[dict[str, Any]]) -> list[Call]:
    """The results of a reply come in the order in which it asked for them."""
    calls, waiting, replies = [], [], 0
    for event in events:
        if event["event"] == "reply":
            waiting, replies = list(event.get("calls") or []), replies + 1
        elif event["event"] == "tool":
            asked = next((c for c in waiting if c["name"] == event["name"]), None)
            if asked:
                waiting.remove(asked)
            arguments = asked["arguments"] if asked else {}
            arguments = arguments if isinstance(arguments, dict) else {"raw": arguments}
            output = str(event.get("output") or "")
            calls.append(Call(event["name"], arguments, bool(event["success"]), output, replies))
    return calls


def _count_tokens(events: list[dict[str, Any]]) -> int:
    used = [event.get("usage") or {} for event in events if event["event"] == "reply"]
    return sum(usage.get("total_tokens") or 0 for usage in used)


def _count_repeated_reads(calls: list[Call]) -> int:
    seen: set[str] = set()
    repeated = 0
    for call in calls:
        if call.is_edit:
            name = call.path.rpartition("/")[2]
            seen = {words for words in seen if name not in words}
        elif call.tool == "read_file" and call.success:
            repeated += call.words in seen
            seen.add(call.words)
    return repeated


def _get_changed_names(patch: str) -> set[str]:
    """The functions and classes around the changed lines."""
    places = [line for line in patch.splitlines() if line.startswith(("@@", "+", "-"))]
    return {name for line in places for name in DEFINED.findall(line)}


def _describe_work(calls: list[Call], patch: str) -> dict[str, bool | None]:
    edits = [number for number, call in enumerate(calls) if call.is_edit]
    changed = [name for name in find_changed(patch) if not name.endswith(ASIDE[:2])]
    # What a command changed, as sed does, has no known time. So nothing is before or after.
    by_command = [f for f in changed if not any(calls[n].path.endswith(f) for n in edits)]
    if not edits or by_command:
        steps = ("looked_first", "ran_before_edit", "searched_callers", "verified_after")
        return {"edited": bool(edits or changed)} | dict.fromkeys(steps)
    before, after = calls[: edits[0]], calls[edits[-1] + 1 :]
    name = calls[edits[0]].path.rpartition("/")[2]
    names = _get_changed_names(patch)
    searches = [call.words for call in calls if call.searches]
    return {
        "edited": True,
        "looked_first": any(name in c.words + c.output for c in before if c.tool in LOOKS | {"shell"}),
        "ran_before_edit": any(call.runs_code for call in before),
        "searched_callers": any(n in s for n in names for s in searches) if names else None,
        "verified_after": any(call.runs_code and call.success for call in after),
    }


def _describe_check(events: list[dict[str, Any]]) -> dict[str, int | bool | None]:
    """The check before "done": how many cases, and did it ever object?"""
    checks = [event for event in events if event["event"] == "check"]
    if not checks:
        return {"check_cases": 0, "check_objected": None, "check_had_a_problem": None}
    return {
        "check_cases": len(checks[-1]["cases"]),
        "check_objected": any(False in check["cases"].values() for check in checks),
        "check_had_a_problem": any(check.get("problem") for check in checks),
    }


def observe(
    traces: Iterable[Path], prompt: str, patch: str, known_fix: str
) -> dict[str, bool | int | None]:
    """Empty if there is no trace of the agent, as for another agent than ours."""
    main: list[dict[str, Any]] = []
    tokens = {"helper_tokens": 0, "check_tokens": 0}
    for file in sorted(traces):
        events = _read(file)
        asked = next((e.get("message") or "" for e in events if e["event"] == "run"), "")
        if asked == prompt:
            main = events
        else:
            tokens["check_tokens" if asked.startswith(CHECKER) else "helper_tokens"] += _count_tokens(events)
    if not main:
        return {}
    calls = _get_calls(main)
    nexts = [(c, next((d for d in calls[n:] if d.reply > c.reply), None)) for n, c in enumerate(calls)]
    known = find_changed(known_fix)
    # A model can invent a name, and records are public. So it is not written down.
    names = [call.tool if call.tool in CONTAINER_TOOLS else "other" for call in calls]
    used = {f"used_{name}": names.count(name) for name in names}
    return {
        **_describe_work(calls, patch),
        **_describe_check(main),
        "calls": len(calls),
        "failed_calls": sum(not call.success for call in calls),
        # Another way in the next reply, and it worked.
        "recovered_calls": sum(
            not call.success and after is not None and after.success and after.words != call.words
            for call, after in nexts
        ),
        "repeated_reads": _count_repeated_reads(calls),
        "places_known": len(known),
        "places_found": len(known & find_changed(patch)),
        "helper_calls": sum(call.tool.startswith(HELPER) for call in calls),
        **tokens,
        **dict(sorted(used.items())),
    }
