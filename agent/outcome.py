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
    answer: str | None = None  # only when completed
    # Did a check pass after the last change? None if there was nothing to check. If
    # False, `reason` says what is missing.
    verified: bool | None = None

    @property
    def completed(self) -> bool:
        return self.status is Status.COMPLETED
