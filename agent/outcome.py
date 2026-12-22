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

    @property
    def completed(self) -> bool:
        return self.status is Status.COMPLETED
