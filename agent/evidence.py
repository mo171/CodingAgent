"""What the harness saw of the work: for the user it is worth more than the word of the
model. It reports facts and gives no verdict, because it cannot know if they are enough."""

from __future__ import annotations
from collections import Counter
from typing import Callable

from utils.files import FileKind, classify
from workspace.checks import get_check_name, split_command
from workspace.workspace import Changed, Ran, Workspace

# Only these can be wrong in a way that a test or a build would show.
CHECKED_KINDS = {FileKind.CODE, FileKind.TEST}
SHOWN_CHECKS = 5
SHOWN_CHARS = 120


class Evidence:
    """What happened to the project in one run."""

    # How often the model hears about a problem. After that the run ends as it is.
    ALLOWED = {"broken": 2, "todos": 1}

    def __init__(self, workspace: Workspace, get_todos: Callable[[], list[str]]):
        self._workspace = workspace
        self._start = len(workspace.facts)
        self._get_todos = get_todos
        self._todos_before = get_todos()
        self._asked: Counter[str] = Counter()

    def ask(self) -> str | None:
        """What is certainly not finished, so that the model may not end yet, or None."""
        notes = []
        if (broken := self._list_broken()) and self._may_ask("broken"):
            notes.append(f"There are still syntax errors: {broken}. Fix them.")

        todos = self._get_todos()
        # Only if it worked on the list now. An old list is not a problem of this run.
        if todos and todos != self._todos_before and self._may_ask("todos"):
            items = "\n".join(f"- {item}" for item in todos)
            notes.append(
                f"These to-dos are still open:\n{items}\nDo them, or update the list "
                "if they are done or no longer needed."
            )
        return "[Harness] " + "\n\n".join(notes) if notes else None

    def stop_asking(self) -> None:
        self._asked.update(self.ALLOWED)

    def _may_ask(self, problem: str) -> bool:
        self._asked[problem] += 1
        return self._asked[problem] <= self.ALLOWED[problem]

    def report(self) -> str:
        """Which checks ran after the last change of code, and how they ended. Empty if
        no code was changed."""
        facts = self._workspace.facts[self._start :]
        created = {
            file for fact in facts if isinstance(fact, Changed) for file in fact.created
        }
        changes = [
            number
            for number, fact in enumerate(facts)
            if isinstance(fact, Changed) and self._matters(fact, created)
        ]
        if not changes:
            return ""

        results: dict[str, str] = {}
        for fact in facts[changes[-1] :]:
            if isinstance(fact, Ran) and _is_check(fact.command):
                results.pop(fact.command, None)  # the last ones are shown
                code = fact.exit_code
                results[fact.command] = "stopped" if code is None else f"exit code {code}"
        report = "After the last change of code, no test, build or program ran."
        if results:
            shown = [f"`{_shorten(c)}` ({end})" for c, end in results.items()]
            more = len(shown) - SHOWN_CHECKS
            report = "Ran after the last change of code: " + ", ".join(shown[-SHOWN_CHECKS:])
            report += f", and {more} more." if more > 0 else "."
        if broken := self._list_broken():
            report += f" There are syntax errors: {broken}."
        return report

    def _list_broken(self) -> str:
        # Not settings: a tsconfig.json with comments is fine and no valid JSON.
        broken = self._workspace.broken.items()
        return "; ".join(
            f"{file}, {error}" for file, error in broken if classify(file) in CHECKED_KINDS
        )

    def _matters(self, change: Changed, created: set[str]) -> bool:
        """Not a script that was only made to try something, and is gone again."""
        return any(
            classify(file) in CHECKED_KINDS
            and not (file in created and not (self._workspace.root / file).exists())
            for file in change.files
        )


def _is_check(command: str) -> bool:
    return any(get_check_name(part) for part, _ in split_command(command))


def _shorten(command: str) -> str:
    command = " ".join(command.split())
    return command if len(command) <= SHOWN_CHARS else command[:SHOWN_CHARS] + "…"
