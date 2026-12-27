"""What the harness saw of the work: for the user it is worth more than the word of the
model. It reports facts and gives no verdict, because it cannot know if they are enough."""

from __future__ import annotations
from collections import Counter
from typing import Callable

from agent.plan import PlannedWork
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
    ALLOWED = {"broken": 2, "todos": 1, "cases": 1, "no plan": 1}

    def __init__(
        self,
        workspace: Workspace,
        get_todos: Callable[[], list[str]],
        get_work: Callable[[], PlannedWork | None] = lambda: None,
        plan_is_missing: Callable[[], bool] = lambda: False,
    ):
        self._workspace = workspace
        self._start = len(workspace.facts)
        self._get_todos = get_todos
        self._get_work = get_work
        self._plan_is_missing = plan_is_missing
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
        if self._plan_is_missing() and self._may_ask("no plan"):
            notes.append(
                "You are in plan mode, and the user cannot start what you only wrote as "
                "text. If the request is about a change, send the plan with present_plan. "
                "If it was only a question, give the answer once more."
            )
        work = self._get_work()
        if work and self._has_changes() and self._may_ask("cases"):
            cases = "\n".join(f"- {c.when} → {c.then}" for c in work.plan.cases)
            notes.append(
                f"The plan promised:\n{cases}\nRun now what you have not run since your last "
                "change, with real input. Then say for each case what came out. "
                + work.compare(self._workspace)
            )
        return "[Harness] " + "\n\n".join(notes) if notes else None

    def _has_changes(self) -> bool:
        return any(isinstance(f, Changed) for f in self._workspace.facts[self._start :])

    def stop_asking(self) -> None:
        self._asked.update(self.ALLOWED)

    def _may_ask(self, problem: str) -> bool:
        self._asked[problem] += 1
        return self._asked[problem] <= self.ALLOWED[problem]

    def report(self, tried: bool = False) -> str:
        """Which checks ran after the last change of code, and how they ended, and where
        the work and the plan differ. Empty if nothing was changed. With `tried`, somebody
        else did run something."""
        work = self._get_work()
        difference = work.compare(self._workspace) if work and self._has_changes() else ""
        return " ".join(filter(None, [self._report_checks(tried), difference]))

    @property
    def changed_code(self) -> bool:
        return bool(self._find_changes())

    def _find_changes(self) -> list[int]:
        """Where in the facts of this run code was changed."""
        facts = self._workspace.facts[self._start :]
        created = {
            file for fact in facts if isinstance(fact, Changed) for file in fact.created
        }
        return [
            number
            for number, fact in enumerate(facts)
            if isinstance(fact, Changed) and self._matters(fact, created)
        ]

    def _report_checks(self, tried: bool) -> str:
        facts = self._workspace.facts[self._start :]
        changes = self._find_changes()
        if not changes:
            return ""

        results: dict[str, str] = {}
        for fact in facts[changes[-1] :]:
            if isinstance(fact, Ran) and _is_check(fact.command):
                results.pop(fact.command, None)  # the last ones are shown
                code = fact.exit_code
                results[fact.command] = "stopped" if code is None else f"exit code {code}"
        report = "After the last change of code, no test, build or program ran."
        if tried:
            report = ""
        if results:
            shown = [f"`{_shorten(c)}` ({end})" for c, end in results.items()]
            more = len(shown) - SHOWN_CHECKS
            report = "Ran after the last change of code: " + ", ".join(shown[-SHOWN_CHECKS:])
            report += f", and {more} more." if more > 0 else "."
        if broken := self._list_broken():
            report += f" There are syntax errors: {broken}."
        return report.strip()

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
