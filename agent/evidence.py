"""Is it true that the work is done? The harness looks, it does not take the model's
word for it."""

from __future__ import annotations
from collections import Counter
from typing import Callable

from utils.files import FileKind, classify
from workspace.checks import NOT_FOUND, Proof, blames_check, read_command
from workspace.workspace import Changed, Ran, Workspace

# Only these can be wrong in a way that a test or a build would show.
CHECKED_KINDS = {FileKind.CODE, FileKind.TEST}


class Evidence:
    """What speaks for and against the work of one run."""

    # How often the model hears about a problem. After that the run ends as it is.
    ALLOWED = {"broken": 2, "failed": 2, "unchecked": 1, "todos": 1}

    def __init__(
        self,
        workspace: Workspace,
        get_todos: Callable[[], list[str]],
        can_check: bool,
        checks: list[str],
    ):
        self._workspace = workspace
        self._start = len(workspace.facts)
        self._get_todos = get_todos
        self._todos_before = get_todos()
        self._can_check = can_check  # without a shell nothing can be tried out
        self._checks = checks
        self._asked: Counter[str] = Counter()
        self._changes_when_failed = -1  # when it last heard of a failed check

    def ask(self) -> str | None:
        """What the model still has to do before it may finish, or None."""
        notes = []
        problem, text = self._find_problem()
        if problem and self._may_ask(problem):
            if problem == "unchecked" and self._checks:
                text += f" This project has: {', '.join(f'`{c}`' for c in self._checks)}."
            notes.append(text)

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
        if self._asked[problem] >= self.ALLOWED[problem]:
            return False
        if problem == "failed":
            # It heard that and changed nothing: that was its answer.
            changes = sum(isinstance(fact, Changed) for fact in self._workspace.facts)
            if changes == self._changes_when_failed:
                return False
            self._changes_when_failed = changes
        self._asked[problem] += 1
        return True

    def judge(self) -> tuple[bool | None, str]:
        """Is the work verified, and if not, why? None if there is nothing to verify."""
        if not self._changed_code():
            return None, ""
        problem, _ = self._find_problem(always=True)
        reasons = {
            "broken": f"syntax errors in {', '.join(self._get_broken())}",
            "failed": f"this check failed: {', '.join(self._read_checks()[1].values())}",
            "unchecked": "nothing was run after the last change that could show an error",
        }
        return (False, reasons[problem]) if problem else (True, "")

    def _find_problem(self, always: bool = False) -> tuple[str | None, str]:
        if not self._changed_code():
            return None, ""
        if broken := self._get_broken():
            errors = "; ".join(f"{file}, {error}" for file, error in broken.items())
            return "broken", f"There are still syntax errors: {errors}. Fix them."

        state, failed = self._read_checks()
        if failed:
            return "failed", (
                f"This check failed and did not pass since: {', '.join(failed.values())}. "
                "Fix the cause and run it again. If the failure has nothing to do with "
                "your change, say so in your answer."
            )
        if state == "passed" or not (self._can_check or always):
            return None, ""
        if state == "hidden":
            return "unchecked", (
                "Whether your last check passed cannot be seen: the exit code may come "
                "from another command in that line, such as a pipe. Run the check alone."
            )
        return "unchecked", (
            "You changed code, and nothing was run after the last change that would show "
            "whether it works. Valid syntax is not enough. Run the tests, the build or the "
            "program itself."
        )

    def _get_broken(self) -> dict[str, str]:
        # Not settings: a tsconfig.json with comments is fine and no valid JSON.
        broken = self._workspace.broken.items()
        return {f: error for f, error in broken if classify(f) in CHECKED_KINDS}

    def _changed_code(self) -> bool:
        return any(
            isinstance(fact, Changed) and self._matters(fact)
            for fact in self._workspace.facts[self._start :]
        )

    @staticmethod
    def _matters(change: Changed) -> bool:
        return any(classify(file) in CHECKED_KINDS for file in change.files)

    def _read_checks(self) -> tuple[str, dict[str, str]]:
        """How it stands after the last change, and the checks that failed and have not
        passed since: name -> command."""
        state = "unchecked"
        failed: dict[str, str] = {}
        for fact in self._workspace.facts[self._start :]:
            if isinstance(fact, Changed):
                if self._matters(fact):
                    state = "unchecked"
                continue
            proof, names = read_command(fact.command)
            if proof is Proof.NONE or fact.exit_code is None or self._did_not_run(fact):
                continue
            if fact.exit_code and not blames_check(fact.command):
                state = "hidden" if state != "passed" else state
            elif fact.exit_code:
                state = "failed"
                failed.update({name: f"`{fact.command[:200]}`" for name in names})
            elif proof is Proof.HIDDEN:
                state = "hidden" if state != "passed" else state
            else:
                state = "passed"
                for name in names:
                    failed.pop(name, None)
        return state, failed

    @staticmethod
    def _did_not_run(fact: Ran) -> bool:
        """The program does not exist here. That says nothing about the code."""
        return bool(fact.exit_code) and bool(NOT_FOUND.search(fact.errors))
