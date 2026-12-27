"""A plan that somebody else could build from, and whether it fits the project.

The model writes it. Everything here is checked without a model: a plan that names a file
which does not exist, or forgets who uses a function, is wrong however good it sounds.
"""

from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, Field

from tools.search.outline import find_symbols, get_similar_names, get_symbols
from tools.search.usages import Project
from utils.files import FileKind, classify, list_files
from utils.lenient import Line, Rows
from utils.paths import resolve_path
from workspace.workspace import Changed, Workspace

SHOWN_FILES = 5


class Finding(BaseModel):
    fact: Line = Field(..., description="What you saw in the code that decides something")
    place: Line = Field(..., description="path or path:line")


class FileChange(BaseModel):
    path: Line
    action: Literal["change", "create", "delete"]
    what: Line = Field(
        ..., description="What exactly: names, signatures, rules, values. No open choices"
    )
    symbols: Rows[Line] = Field(
        default_factory=list,
        description="Existing functions, methods or classes whose behaviour or signature "
        "changes. Not new ones",
    )


class Step(BaseModel):
    title: Line
    files: Rows[FileChange] = Field(default_factory=list)
    check: Line = Field(..., description="How one sees that this step works: a command or try")


class Case(BaseModel):
    when: Line = Field(..., description="Real input or situation")
    then: Line = Field(..., description="What exactly has to come out")


class Plan(BaseModel):
    goal: Line = Field(..., description="What is different afterwards, for the user")
    findings: Rows[Finding] = Field(..., min_length=1)
    approach: Line = Field(..., description="The way chosen, and why it fits this code")
    rejected: Rows[Line] = Field(
        default_factory=list, description="Other real ways, each with the reason against it"
    )
    steps: Rows[Step] = Field(
        ..., min_length=1, description="In this order. The project works after each of them"
    )
    cases: Rows[Case] = Field(
        ...,
        min_length=1,
        description="Everything the request says, also limits, errors, empty input and what "
        "must stay as it is",
    )
    unaffected: Rows[Line] = Field(
        default_factory=list,
        description="Files that use a changed symbol and stay as they are: 'path: why'",
    )
    assumptions: Rows[Line] = Field(
        default_factory=list, description="What you decided without asking the user"
    )
    not_included: Rows[Line] = Field(
        default_factory=list, description="What the user could expect and does not get"
    )

    def list_files(self) -> list[str]:
        return list(dict.fromkeys(file.path for step in self.steps for file in step.files))

    def show(self) -> str:
        """As Markdown."""
        parts = [f"# {self.goal}", self.approach]

        def add(title: str, lines: list[str]) -> None:
            if lines:
                parts.append(f"## {title}\n\n" + "\n".join(lines))

        steps = []
        for number, step in enumerate(self.steps, 1):
            steps.append(f"{number}. **{step.title}**")
            steps += [f"    - {f.action} `{f.path}`: {f.what}" for f in step.files]
            steps.append(f"    - *Check:* {step.check}")
        add("Steps", steps)
        add("Has to work", [f"- {case.when} → {case.then}" for case in self.cases])
        add("Assumed", [f"- {text}" for text in self.assumptions])
        add("Not included", [f"- {text}" for text in self.not_included])
        add("Why this way", [f"- {f.fact} (`{f.place}`)" for f in self.findings])
        add("Other ways", [f"- {text}" for text in self.rejected])
        add("Uses it, stays as it is", [f"- {text}" for text in self.unaffected])
        return "\n\n".join(parts)


def find_problems(plan: Plan, workspace: Workspace) -> dict[str, str]:
    """What does not fit the project as it is. The key says what it is about, because the
    same problem can come back in other words."""
    return {
        **_check_files(plan, workspace),
        **_check_places(plan, workspace),
        **_check_symbols(plan, workspace),
        **_check_tests(plan, workspace),
    }


def _check_files(plan: Plan, workspace: Workspace) -> dict[str, str]:
    problems = {}
    planned: dict[Path, bool] = {}  # what earlier steps did -> is it there now?
    for file in (file for step in plan.steps for file in step.files):
        path = resolve_path(workspace.root, file.path)
        key = f"{file.action} {_name(file.path, workspace)}"
        if not path.is_relative_to(workspace.root):
            problems[key] = f"{file.path} is outside the project."
            continue
        exists = planned.get(path, path.is_file())
        if file.action == "create" and exists:
            problems[key] = f"{file.path} already exists, so it cannot be created."
        elif file.action != "create" and not exists:
            problems[key] = f"{file.path} does not exist, so it cannot be {file.action}d."
        elif file.action == "change" and path not in planned:
            if not workspace.was_seen(path):
                problems[key] = f"You have not read {file.path}, but plan to change it."
        planned[path] = file.action != "delete"
    return problems


def _check_places(plan: Plan, workspace: Workspace) -> dict[str, str]:
    wrong = [
        problem
        for finding in plan.findings
        if (problem := _check_place(finding.place, workspace))
    ]
    return {"places": " ".join(wrong)} if wrong else {}


def _check_place(place: str, workspace: Workspace) -> str | None:
    """Reads "a.py", "a.py:3-5", "a.py:3,8", "a.py:Name" and "a.py:3, b.py:Name"."""
    path = None
    for part in re.split(r"[,;]\s*", place.replace("`", "")):
        name, _, rest = part.strip().partition(":")
        if re.fullmatch(r"[\d\s-]+", name) and path:
            name, rest = "", name  # one more line of the same file
        elif path is None or "/" in name or (workspace.root / name).exists():
            path = resolve_path(workspace.root, name)
            if not path.exists():
                return f"There is no {name}."
        lines = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", rest)
        if lines and path.is_file():
            try:
                total = workspace.read(path).content.count("\n") + 1
            except (OSError, ValueError) as e:
                return f"{path.name} cannot be read: {e}."
            if int(lines[2] or lines[1]) > total:
                return f"{path.name} has only {total} lines, not {rest.strip()}."
    return None


def _check_symbols(plan: Plan, workspace: Workspace) -> dict[str, str]:
    changes = [file for step in plan.steps for file in step.files if file.symbols]
    if not changes:
        return {}
    project = Project(workspace.root)
    known = {_name(path, workspace) for path in plan.list_files()}
    problems = {}
    for file in changes:
        name = _name(file.path, workspace)
        symbols = get_symbols(name, project.read(name)) if name in project.files else None
        if not symbols:
            continue  # new, or a language nobody here can read
        for wanted in file.symbols:
            key = f"{name}:{wanted}"
            found = find_symbols(symbols, wanted)
            if not found:
                # A constant or an attribute is no symbol, but it can be there.
                last = re.split(r"[.:]", wanted.rstrip("()"))[-1]
                if not re.search(rf"\b{re.escape(last)}\b", project.read(name)):
                    similar = ", ".join(get_similar_names(symbols, wanted))
                    problems[key] = f"There is no {wanted} in {file.path}. It has: {similar}."
                continue
            if found[0].kind not in {"function", "method"}:
                continue  # who only uses a class hardly ever cares what is new in it
            forgotten = [
                user
                for user in project.find_usages(found[0].name, name).likely
                if user not in known and not any(user in text for text in plan.unaffected)
            ]
            if forgotten:
                shown = ", ".join(forgotten[:SHOWN_FILES])
                more = len(forgotten) - SHOWN_FILES
                shown += f" and {more} more" if more > 0 else ""
                problems[key] = (
                    f"{wanted} in {file.path} changes, and the plan says nothing about who "
                    f"uses it: {shown}. Look there. Change them in a step, or say under "
                    "'unaffected' why they stay."
                )
    return problems


def _check_tests(plan: Plan, workspace: Workspace) -> dict[str, str]:
    kinds = {classify(_name(path, workspace)) for path in plan.list_files()}
    if FileKind.CODE not in kinds or FileKind.TEST in kinds:
        return {}
    if not any(classify(file) is FileKind.TEST for file in list_files(workspace.root)):
        return {}
    return {"tests": "The project has tests, but no step adds or changes one."}


def _name(path: str, workspace: Workspace) -> str:
    resolved = resolve_path(workspace.root, path)
    if resolved.is_relative_to(workspace.root):
        return resolved.relative_to(workspace.root).as_posix()
    return path


@dataclass(frozen=True)
class PlannedWork:
    """An approved plan that is being carried out."""

    plan: Plan
    # Where the work begins in workspace.facts. None if that was in another session.
    start: int | None = None

    def compare(self, workspace: Workspace) -> str:
        """Where the work and the plan differ."""
        if self.start is None:
            return ""
        changed: dict[str, None] = {}
        for fact in workspace.facts[self.start :]:
            if isinstance(fact, Changed):
                # Not what was only made to try something, and is gone again.
                kept = (f for f in fact.files if f not in fact.created or _exists(f, workspace))
                changed.update(dict.fromkeys(kept))
        planned = [_name(path, workspace) for path in self.plan.list_files()]
        parts = []
        for title, files in (
            ("Planned but not changed", [f for f in planned if f not in changed]),
            ("Changed but not planned", [f for f in changed if f not in planned]),
        ):
            if files:
                more = len(files) - SHOWN_FILES
                shown = ", ".join(files[:SHOWN_FILES])
                parts.append(f"{title}: {shown}" + (f" and {more} more." if more > 0 else "."))
        return " ".join(parts)


def _exists(file: str, workspace: Workspace) -> bool:
    return (workspace.root / file).exists()
