from dataclasses import dataclass
from enum import Enum


class Status(str, Enum):
    COMPLETED = "completed"
    STOPPED = "stopped"  # the harness ended it: a limit, or no progress
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Outcome:
    """How a run ended. Every run has exactly one, and only it says whether it worked."""

    status: Status
    reason: str = ""
    answer: str | None = None  # if stopped, how far it came
    # What the harness saw: which checks ran after the last change of code, and how they
    # ended. Empty if no code was changed.
    checks: str = ""

    @property
    def completed(self) -> bool:
        return self.status is Status.COMPLETED
