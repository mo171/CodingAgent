"""How much of the free plan a run uses: traces + steps + scores."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from statistics import median

from evals.monitor.clock import Clock
from evals.monitor.lines import read_json
from evals.monitor.scores import make_scores
from evals.monitor.sender import MONTHLY_BUDGET
from evals.monitor.trial import BadMeta, TrialView, check_meta, is_held_back, read_outcome


@dataclass(frozen=True)
class Units:
    traces: int = 0
    steps: int = 0
    scores: int = 0

    @property
    def total(self) -> int:
        return self.traces + self.steps + self.scores

    def __add__(self, other: Units) -> Units:
        return Units(
            self.traces + other.traces, self.steps + other.steps, self.scores + other.scores
        )

    def __str__(self) -> str:
        return f"{self.total} units ({self.traces} traces, {self.steps} steps, {self.scores} scores)"


def count_trial(folder: Path) -> Units | None:
    """The same code that sends them counts them. None if it is no usable trial."""
    meta = read_json(folder / "meta.json")
    if meta is None or read_outcome(folder) is None:
        return None
    try:
        check_meta(meta)
    except BadMeta:
        return None
    record = read_json(folder / "record.json")
    scores = len(make_scores(meta, record)[0]) if record else 0
    if is_held_back(meta):
        return Units(scores=scores)
    return Units(1, len(TrialView(folder, meta, Clock()).read()), scores)


def count_folders(folders: list[Path]) -> tuple[dict[Path, Units], int]:
    """The ended trials, and how many could not be counted."""
    counts = {folder: count_trial(folder) for folder in folders}
    found = {folder: units for folder, units in counts.items() if units}
    return found, len(counts) - len(found)


def estimate_plan(tasks: int, trials: int, known: list[Units]) -> int:
    """From the middle one of the trials that are already here."""
    return round(tasks * trials * median(units.total for units in known))


def compare(total: int, used: int = 0, budget: int = MONTHLY_BUDGET) -> str:
    left = budget - used
    share = f"{100 * total / budget:.0f}% of the {budget} units of a month"
    if total <= left:
        return f"{share}. It fits: {left} are left by our own count"
    return f"{share}. It does NOT fit: only {left} are left by our own count"
