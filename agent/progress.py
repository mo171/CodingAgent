from collections import Counter
import json
from typing import Any

from tools.base import ToolResult


class Progress:
    """Notices when a run goes in circles.

    Only what the tools did counts, not what the model says. The same call with a new
    result, such as asking whether a build is ready, is progress.
    """

    WARN_AT = 3
    STOP_AT = 5
    FAILED_TURNS = 6

    def __init__(self) -> None:
        self._seen: set[tuple[str, ...]] = set()
        self._repeated: Counter[tuple[str, ...]] = Counter()
        self._turn: set[tuple[str, ...]] = set()
        self._turn_succeeded = False
        self._failed_turns = 0
        self.moved = False  # did the last turn bring something new?

    def start_turn(self) -> None:
        self._turn.clear()
        self._turn_succeeded = False
        self.moved = False

    def record(self, name: str, arguments: dict[str, Any], result: ToolResult) -> str | None:
        """Returns a warning for the model if it repeats itself."""
        call = json.dumps(arguments, sort_keys=True, default=str)
        step = (name, call, result.to_model_output())

        if result.success:
            self._turn_succeeded = True
            if step not in self._seen:
                self.moved = True
                self._repeated.clear()
        self._seen.add(step)

        # Several equal calls in one reply are one repetition, not many.
        if step not in self._turn:
            self._turn.add(step)
            self._repeated[step] += 1

        count = self._repeated[step]
        if count < self.WARN_AT:
            return None
        return (
            f"[Harness] You made this call {count} times and always got this result. "
            "Making it again will not help. Try something else, or explain what "
            "stops you."
        )

    def end_turn(self) -> str | None:
        """Returns the reason to stop, if there is one."""
        self._failed_turns = 0 if self._turn_succeeded else self._failed_turns + 1

        for step in self._turn:
            if self._repeated[step] >= self.STOP_AT:
                return f"{step[0]} gave the same result {self.STOP_AT} times in a row"
        if self._failed_turns >= self.FAILED_TURNS:
            return f"every tool call failed {self.FAILED_TURNS} times in a row"
        return None
