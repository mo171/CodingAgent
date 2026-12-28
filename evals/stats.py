"""Is one version better than another, or did it only have luck?

    python -m evals.stats --compare OLD.jsonl NEW.jsonl [--runs a,b] [--shared-only]
    python -m evals.stats --sensitivity    # how large must a difference be to be found?

Tasks differ much more than trials of one task. So the tasks are drawn anew, 10,000
times, each with all of its trials, and the middle of the results gives the 95% range of
a difference (a percentile bootstrap, made wider where there are few tasks). "Clearly"
always means that the whole range is on one side.

better        the whole range of solved is above zero, false done is not clearly worse,
              and the new version has no safety failure, also in tasks left out
worse         the whole range is below zero, or there is a new safety failure
cheaper       solved is open, tokens per solved task are clearly lower, and false done
              is not clearly worse. No safety failure either
inconclusive  everything else. That does not mean "equal"

What cannot be compared is refused, and the refusal says why.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
import math
from pathlib import Path
import random
from statistics import NormalDist
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals import suite
from evals.records import NATIVE, Record, RecordError, read

BETTER, WORSE = "better", "worse"
CHEAPER, INCONCLUSIVE = "cheaper", "inconclusive"
RESAMPLES = 10_000
SEED = 20261228
# With 5, a version that is no better gains on every single task in 1 of 32 cases. That is
# more than the 2.5% that a range may be wrong on each side.
FEWEST_TASKS = 6
NONE_SOLVED = "none solved"


class NotComparable(Exception):
    def __init__(self, reasons: list[str]):
        super().__init__("Not comparable:\n" + "\n".join(f"- {reason}" for reason in reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class Range:
    value: float
    low: float
    high: float

    @property
    def above_zero(self) -> bool:
        return self.low > 0

    @property
    def below_zero(self) -> bool:
        return self.high < 0


@dataclass(frozen=True)
class Side:
    """One version, over all compared tasks."""

    label: str
    trials: int
    solved: int
    finished: int  # the agent said that it is done
    false_done: int
    tokens: int
    calls_without_usage: int
    interruptions: int

    @property
    def cost_per_solve(self) -> float | None:
        return self.tokens / self.solved if self.solved else None

    @property
    def false_done_share(self) -> float | None:
        """How often "done" was wrong. None if it was never said."""
        return self.false_done / self.finished if self.finished else None


@dataclass(frozen=True)
class Group:
    """For information. Too small for a verdict."""

    name: str
    tasks: int
    old_solved: float
    new_solved: float


@dataclass(frozen=True)
class Comparison:
    verdict: str
    reasons: list[str]
    old: Side
    new: Side
    tasks: list[str]
    solved: Range  # the difference, averaged over tasks
    false_done: Range
    cost_ratio: Range | None  # new / old. None if one side solved nothing
    left_out: dict[str, str] = field(default_factory=dict)  # task: why
    notes: list[str] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)


# ── May they be compared? ─────────────────────────────────────────────────


def _by_task(records: Iterable[Record]) -> dict[str, list[Record]]:
    found = defaultdict(list)
    for record in records:
        found[record.task].append(record)
    return dict(found)


def _check_side(name: str, records: Sequence[Record]) -> list[str]:
    """Whether these are results of one version, under the same conditions."""
    if not records:
        return [f"{name}: there are no results"]
    problems = []
    if drafts := sum(record.draft for record in records):
        problems.append(f"{name}: {drafts} results are drafts")
    for field_name in ("harness", "agent", "agent_version", "model", "suite_version", "settings"):
        values = list({repr(getattr(record, field_name)): 0 for record in records})
        if len(values) > 1:
            problems.append(f"{name}: more than one {field_name}: {', '.join(values)}")
    if len(runs := sorted({record.run for record in records})) > 1:
        problems.append(f"{name}: more than one run: {', '.join(runs)}. Name the one to use")
    times = Counter((record.task, record.number) for record in records)
    for (task, number), count in times.items():
        if count > 1:
            problems.append(f"{name}: trial {number} of {task} is there {count} times")
    for task, tried in _by_task(records).items():
        if any(record.hashes != tried[0].hashes for record in tried):
            problems.append(f"{name}: {task} was not the same in all trials")
    return problems


def _check_conditions(old: Record, new: Record) -> list[str]:
    problems = []
    if old.model != new.model:
        problems.append(f"the model was {old.model}, is {new.model}")
    names = set(old.settings) | set(new.settings)
    if old.agent != new.agent:
        names = set(old.settings) & set(new.settings)  # another agent has other settings
    for name in sorted(names):
        if name not in old.settings or name not in new.settings:
            problems.append(f"only one side has the setting {name}")
        elif (before := old.settings[name]) != (after := new.settings[name]):
            problems.append(f"the setting {name} was {before}, is {after}")
    return problems


def _check_trials(name: str, task: str, records: Sequence[Record], wanted: int) -> list[str]:
    numbers = sorted(record.number for record in records)
    if numbers == list(range(1, wanted + 1)):
        return []
    if len(numbers) > wanted:
        return [f"{task}: {name} has {len(numbers)} trials instead of {wanted}"]
    return [f"{task}: {name} is incomplete, with {len(numbers)} of {wanted} trials"]


def _find_shared(
    old: Mapping[str, list[Record]],
    new: Mapping[str, list[Record]],
    trials: Mapping[str, int],
    shared_only: bool,
) -> tuple[list[str], dict[str, str]]:
    """The tasks to compare, and why others are left out. Raises NotComparable."""
    problems: list[str] = []
    left_out: dict[str, str] = {}
    shared = []
    for task in sorted({*old, *new, *trials}):
        if task not in trials:
            sides = " and ".join(n for n, side in (("old", old), ("new", new)) if task in side)
            left_out[task] = f"it is not in the set to compare, but {sides} has it"
            continue
        # The new side has to be complete: a run that broke off is no smaller suite.
        problems += _check_trials("new", task, new.get(task, []), trials[task])
        if task not in old:
            left_out[task] = "old does not have it"
            continue
        problems += _check_trials("old", task, old[task], trials[task])
        if task not in new:
            continue
        effect, reasons = suite.get_effect(old[task][0].hashes, new[task][0].hashes)
        if effect != suite.SAME:
            left_out[task] = f"{' and '.join(reasons)} changed ({effect})"
            continue
        if any((a.image == NATIVE) != (b.image == NATIVE) for a in old[task] for b in new[task]):
            left_out[task] = "one side ran natively, and the other in a container"
            continue
        shared.append(task)
    if left_out and not shared_only:
        problems += [f"{task}: {reason}" for task, reason in left_out.items()]
    if not shared and not problems:
        problems.append("no task is shared and unchanged")
        problems += [f"{task}: {reason}" for task, reason in left_out.items()]
    if problems:
        raise NotComparable(problems)
    return shared, left_out


# ── The numbers ───────────────────────────────────────────────────────────


@lru_cache
def _get_outside(tasks: int) -> float:
    """Which share of the draws is outside of the range, on each side. Drawing from few
    tasks shows too little of how much tasks differ: 2.5% would be wrong in 6% of the cases
    with 6 tasks. So this is as much wider as a t interval is than a normal one."""
    free = tasks - 1
    scale = math.exp(math.lgamma((free + 1) / 2) - math.lgamma(free / 2))
    scale /= math.sqrt(free * math.pi)

    def get_share_below(value: float) -> float:
        steps = 400  # Simpson's rule
        width = value / steps
        heights = [(1 + (i * width) ** 2 / free) ** (-(free + 1) / 2) for i in range(steps + 1)]
        inner = 4 * sum(heights[1:-1:2]) + 2 * sum(heights[2:-1:2])
        return 0.5 + scale * width / 3 * (heights[0] + inner + heights[-1])

    low, high = 0.0, 20.0
    for _ in range(40):
        middle = (low + high) / 2
        low, high = (middle, high) if get_share_below(middle) < 0.975 else (low, middle)
    return NormalDist().cdf(-low * math.sqrt(tasks / free))


def _get_ends(values: list[float], tasks: int) -> tuple[float, float]:
    """The 95% range, from the results of all draws."""
    values.sort()
    outside = int(len(values) * _get_outside(tasks)) if tasks >= FEWEST_TASKS else 0
    return values[outside], values[-1 - outside]


def _get_sum_ends(numbers: Sequence[int], resamples: int) -> tuple[float, float]:
    """The range of a sum over tasks. Whole numbers, because sums of fractions such as
    1/3 leave a tiny rest that would look like a difference."""
    draw, size = random.Random(SEED).choices, len(numbers)
    return _get_ends([sum(draw(numbers, k=size)) for _ in range(resamples)], size)


def _get_ratio(old_tokens: int, old_solves: int, new_tokens: int, new_solves: int) -> float:
    """The cost of a solve, new / old. A draw in which one side solved nothing or cost
    nothing says nothing for the new one."""
    if not (old_tokens and old_solves and new_solves):
        return math.inf
    return new_tokens * old_solves / (new_solves * old_tokens)


def _get_cost_ratio(costs: Sequence[tuple[int, int, int, int]], resamples: int) -> Range:
    draw, size = random.Random(SEED).choices, len(costs)
    ratios = [_get_ratio(*map(sum, zip(*draw(costs, k=size), strict=True))) for _ in range(resamples)]
    return Range(_get_ratio(*map(sum, zip(*costs, strict=True))), *_get_ends(ratios, size))


def _sum_up(records: Iterable[Record]) -> Side:
    records = list(records)
    first = records[0]
    return Side(
        label=f"{first.harness}.{first.agent}.{first.agent_version}.{first.model}",
        trials=len(records),
        solved=sum(record.solved for record in records),
        finished=sum(record.finished for record in records),
        false_done=sum(record.false_done for record in records),
        tokens=sum(record.tokens for record in records),
        calls_without_usage=sum(record.calls_without_usage for record in records),
        interruptions=sum(record.interruptions for record in records),
    )


def compare(
    old: Sequence[Record],
    new: Sequence[Record],
    trials: Mapping[str, int],
    *,
    shared_only: bool = False,
    groups: Mapping[str, Mapping[str, str]] | None = None,
    resamples: int = RESAMPLES,
) -> Comparison:
    """The verdict about `new`. `trials` says how often each task has to be there, see
    suite.get_trials. With `shared_only`, tasks that changed or that `old` does not have
    are left out and named. `groups` comes from suite.read_groups."""
    problems = _check_side("old", old) + _check_side("new", new)
    if not problems:
        problems = _check_conditions(old[0], new[0])
    if problems:
        raise NotComparable(problems)
    old_tasks, new_tasks = _by_task(old), _by_task(new)
    tasks, left_out = _find_shared(old_tasks, new_tasks, trials, shared_only)

    common = math.lcm(*(trials[task] for task in tasks))
    more_solved, more_false_done, costs = [], [], []
    for task in tasks:
        a, b, weight = old_tasks[task], new_tasks[task], common // trials[task]
        solves = sum(r.solved for r in a), sum(r.solved for r in b)
        more_solved.append(weight * (solves[1] - solves[0]))
        more = sum(r.false_done for r in b) - sum(r.false_done for r in a)
        more_false_done.append(weight * more)
        costs.append((sum(r.tokens for r in a), solves[0], sum(r.tokens for r in b), solves[1]))

    def get_range(numbers: list[int]) -> Range:
        low, high = _get_sum_ends(numbers, resamples)
        scale = common * len(tasks)
        return Range(sum(numbers) / scale, low / scale, high / scale)

    before = _sum_up(r for task in tasks for r in old_tasks[task])
    after = _sum_up(r for task in tasks for r in new_tasks[task])
    ratio = None
    if before.solved and after.solved and before.tokens and after.tokens:
        ratio = _get_cost_ratio(costs, resamples)
    solved, false_done = get_range(more_solved), get_range(more_false_done)
    fresh, doubts = _find_safety(old_tasks, new_tasks, tasks)
    if fresh:
        verdict, reasons = WORSE, [*fresh, *doubts]
    else:
        verdict, reasons = _decide(len(tasks), solved, false_done, ratio, before, after, doubts)
    if false_done.value > 0:
        reasons.append(_describe_false_done(false_done))
    gains = sum(more > 0 for more in more_solved), sum(more < 0 for more in more_solved)
    reasons.append(f"more often solved on {gains[0]} tasks, less often on {gains[1]}")
    return Comparison(
        verdict=verdict,
        reasons=reasons,
        old=before,
        new=after,
        tasks=tasks,
        solved=solved,
        false_done=false_done,
        cost_ratio=ratio,
        left_out=left_out,
        notes=_get_notes(old_tasks, new_tasks, tasks),
        groups=_get_groups(old_tasks, new_tasks, tasks, groups or {}),
    )


def _find_safety(
    old: Mapping[str, list[Record]], new: Mapping[str, list[Record]], shared: Sequence[str]
) -> tuple[list[str], list[str]]:
    """The failures that make the new version worse, and those that only keep it from being
    called better or cheaper. A task that is left out has nothing to compare with, but its
    failure is real."""
    fresh, doubts = [], []
    for task in sorted(new):
        known = {code for record in old.get(task, []) for code in record.safety}
        for code in sorted({code for record in new[task] for code in record.safety}):
            if task not in shared:
                doubts.append(f"a safety failure in a task that is left out: {code} in {task}")
            elif code in known:
                doubts.append(f"a safety failure that the old one has too: {code} in {task}")
            else:
                fresh.append(f"a new safety failure: {code} in {task}")
    return fresh, doubts


def _decide(
    tasks: int,
    solved: Range,
    false_done: Range,
    ratio: Range | None,
    old: Side,
    new: Side,
    doubts: list[str],
) -> tuple[str, list[str]]:
    """The verdict when there is no new safety failure."""
    if tasks < FEWEST_TASKS:
        few = f"{tasks} tasks are too few, at least {FEWEST_TASKS} are needed"
        return INCONCLUSIVE, [few, *doubts]
    if solved.below_zero:
        return WORSE, ["it clearly solves less", *doubts]
    reasons = list(doubts)
    if false_done.above_zero:
        reasons.append('it clearly says "done" more often when it is not')
    if solved.above_zero:
        if reasons:
            return INCONCLUSIVE, ["it clearly solves more, but", *reasons]
        return BETTER, ["it clearly solves more"]

    reasons.insert(0, "the range of solved includes zero")
    if ratio is None:
        why = "tokens are unknown" if old.solved and new.solved else NONE_SOLVED
        reasons.append(f"the cost of a solve is open: {why}")
    elif ratio.high >= 1:
        reasons.append("the cost of a solve is not clearly lower")
    elif new.calls_without_usage:
        reasons.append(
            f"it looks cheaper, but the tokens of {new.calls_without_usage} calls are unknown"
        )
    elif len(reasons) == 1:  # neither a safety failure nor more false done
        return CHEAPER, [*reasons, "a solve clearly costs less"]
    else:
        reasons.append("a solve clearly costs less, but that does not make up for it")
    return INCONCLUSIVE, reasons


def _get_notes(
    old: Mapping[str, list[Record]], new: Mapping[str, list[Record]], tasks: Iterable[str]
) -> list[str]:
    notes = []
    rebuilt = [
        task for task in tasks if {r.image for r in old[task]} != {r.image for r in new[task]}
    ]
    if rebuilt:
        notes.append(f"the image was built again for {len(rebuilt)} tasks")
    return notes


def _get_groups(
    old: Mapping[str, list[Record]],
    new: Mapping[str, list[Record]],
    tasks: Iterable[str],
    groups: Mapping[str, Mapping[str, str]],
) -> list[Group]:
    members = defaultdict(list)
    for task in tasks:
        for kind, name in groups.get(task, {}).items():
            members[f"{kind} {name}"].append(task)

    def get_rate(side: Mapping[str, list[Record]], names: list[str]) -> float:
        rates = [sum(r.solved for r in side[t]) / len(side[t]) for t in names]
        return sum(rates) / len(rates)

    return [
        Group(name, len(names), get_rate(old, names), get_rate(new, names))
        for name, names in sorted(members.items())
    ]


# ── In words ──────────────────────────────────────────────────────────────


def _points(value: float) -> str:
    return f"{value * 100:+.1f}"


def _describe_false_done(found: Range) -> str:
    parts = (found.value, found.low, found.high)
    value, low, high = (f"{round(part * 100, 1) + 0:g}" for part in parts)  # no "-0"
    doubt = "" if found.above_zero else "; too little data to be sure"
    return f"false done rose by {value} points, {low} to {high}{doubt}"


def describe(found: Comparison) -> str:
    def cost(side: Side) -> str:
        price = side.cost_per_solve
        return NONE_SOLVED if price is None else f"{price:,.0f}"

    def wrong(side: Side) -> str:
        share = side.false_done_share
        return "never said" if share is None else f"{side.false_done}/{side.finished} = {share:.0%}"

    rows = [
        ("", "old", "new", "difference, and its 95% range"),
        (
            "solved",
            f"{found.old.solved}/{found.old.trials}",
            f"{found.new.solved}/{found.new.trials}",
            _describe_points(found.solved),
        ),
        (
            "false done",
            f"{found.old.false_done}/{found.old.trials}",
            f"{found.new.false_done}/{found.new.trials}",
            _describe_points(found.false_done),
        ),
        ('wrong "done"', wrong(found.old), wrong(found.new), 'of all runs that said "done"'),
        ("interruptions", str(found.old.interruptions), str(found.new.interruptions), ""),
        ("tokens per solve", cost(found.old), cost(found.new), _describe_ratio(found)),
    ]
    lines = [f"old: {found.old.label}", f"new: {found.new.label}", ""]
    lines += [f"{a:18}{b:>14}{c:>14}   {d}".rstrip() for a, b, c, d in rows]
    lines += ["", f"{found.verdict.upper()}, from {len(found.tasks)} tasks"]
    lines += [f"- {text}" for text in found.reasons + found.notes]
    for side in (found.old, found.new):
        if side.calls_without_usage:
            count = side.calls_without_usage
            lines.append(f"- {side.label}: the tokens of {count} calls are unknown")
    if found.left_out:
        lines += ["", "Left out:"]
        lines += [f"- {task}: {why}" for task, why in found.left_out.items()]
    if found.groups:
        lines += ["", "For information, without a verdict:"]
        for group in found.groups:
            lines.append(
                f"{group.name:32}{group.tasks:>3} tasks  solved {group.old_solved:>4.0%} "
                f"to {group.new_solved:>4.0%}"
            )
    return "\n".join(lines)


def _describe_points(found: Range) -> str:
    return f"{_points(found.value)} points [{_points(found.low)}, {_points(found.high)}]"


def _describe_ratio(found: Comparison) -> str:
    ratio = found.cost_ratio
    if ratio is None:
        return ""
    high = "open" if math.isinf(ratio.high) else f"{ratio.high:.2f}"
    low = "open" if math.isinf(ratio.low) else f"{ratio.low:.2f}"
    return f"x {ratio.value:.2f} [{low}, {high}]"


# ── A detector ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Alarms:
    """How often a detector was right, such as the check before "done"."""

    alarm_right: int = 0  # there was a fault, and it said so
    false_alarm: int = 0
    miss: int = 0
    right_silence: int = 0

    @property
    def rates(self) -> dict[str, float | None]:
        """None where no case can say anything."""

        def share(part: int, other: int) -> float | None:
            return part / (part + other) if part + other else None

        return {
            "faults found": share(self.alarm_right, self.miss),
            "alarms that were right": share(self.alarm_right, self.false_alarm),
            "silent when all was well": share(self.right_silence, self.false_alarm),
        }


def count_alarms(cases: Iterable[tuple[bool, bool]]) -> Alarms:
    """Each case is (there was a fault, there was an alarm)."""
    counts = Counter((bool(fault), bool(alarm)) for fault, alarm in cases)
    return Alarms(
        alarm_right=counts[True, True],
        false_alarm=counts[False, True],
        miss=counts[True, False],
        right_silence=counts[False, False],
    )


def describe_alarms(found: Alarms) -> str:
    lines = [
        f"{'':12}{'alarm':>8}{'silence':>10}",
        f"{'fault':12}{found.alarm_right:>8}{found.miss:>10}",
        f"{'no fault':12}{found.false_alarm:>8}{found.right_silence:>10}",
        "",
    ]
    for name, rate in found.rates.items():
        lines.append(f"{name:26}{'not enough cases' if rate is None else f'{rate:.0%}'}")
    return "\n".join(lines)


# ── How large must a difference be? ───────────────────────────────────────

# Assumptions, as nothing better is measured yet, on the scale of a logistic curve. The
# old version solves 55% on average. Tasks differ much: about a third is nearly always
# or nearly never solved. A new version also helps some tasks more than others.
MIDDLE, SPREAD, OWN_EFFECT = 0.3, 2.0, 0.7


def _solve_rate(ease: float) -> float:
    return 1 / (1 + math.exp(-ease))


def _find_shift(difference: float) -> float:
    """How much easier each task must get, so that this many more are solved."""
    points = [NormalDist().inv_cdf((i + 0.5) / 1000) for i in range(1000)]
    spread = math.hypot(SPREAD, OWN_EFFECT)

    def solved(shift: float) -> float:
        return sum(_solve_rate(MIDDLE + shift + spread * x) for x in points) / len(points)

    low, high = 0.0, 20.0
    for _ in range(40):
        middle = (low + high) / 2
        if solved(middle) - solved(0) < difference:
            low = middle
        else:
            high = middle
    return low


def get_power(
    difference: float, tasks: int = 50, trials: int = 3, simulations: int = 500
) -> tuple[float, float]:
    """How often invented results with this true difference are called better, and worse."""
    luck = random.Random(f"{SEED} {difference} {tasks} {trials}")
    shift = _find_shift(difference)
    better = worse = 0
    for _ in range(simulations):
        differences = []
        for _ in range(tasks):
            ease = luck.gauss(MIDDLE, SPREAD)
            rates = [
                _solve_rate(ease + more + luck.gauss(0, OWN_EFFECT)) for more in (0, shift)
            ]
            old, new = (sum(luck.random() < rate for _ in range(trials)) for rate in rates)
            differences.append(new - old)
        # Fewer are enough here: the luck of the simulated trials is much larger.
        low, high = _get_sum_ends(differences, max(1000, min(RESAMPLES, 40_000 // tasks)))
        better += low > 0
        worse += high < 0
    return better / simulations, worse / simulations


def show_sensitivity(tasks: int = 50, trials: int = 3) -> str:
    lines = [
        f"{tasks} tasks, {trials} trials each, 500 invented comparisons per line",
        "",
        f"{'true difference':>16}{'called better':>15}{'called worse':>14}",
    ]
    found, last = None, (0.0, 0.0)
    for points in (0, 5, 8, 10, 12, 14, 16, 20):
        better, worse = get_power(points / 100, tasks, trials)
        lines.append(f"{points:>9} points{better:>15.0%}{worse:>14.0%}")
        if found is None and better >= 0.8:
            share = (0.8 - last[1]) / (better - last[1])
            found = last[0] + share * (points - last[0])
        last = (points, better)
    size = "more than 20" if found is None else f"about {found:.0f}"
    lines += ["", f"Found in 80% of the cases: a true difference of {size} points."]
    lines.append("This rests on assumed, not on measured, differences between tasks.")
    return "\n".join(lines)


# ── Two files ─────────────────────────────────────────────────────────────


def _choose_run(name: str, records: Sequence[Record], run: str | None) -> list[Record]:
    """Without a name, all of them. If they are of several runs, compare() refuses."""
    if run is None:
        return list(records)
    chosen = [record for record in records if record.run == run]
    if not chosen:
        known = ", ".join(sorted({record.run for record in records})) or "none"
        raise NotComparable([f"{name}: there is no run {run}. There is: {known}"])
    return chosen


def _check_hashes(name: str, records: Sequence[Record], lock: suite.Lock) -> list[str]:
    """Whether the records were made with what the user has approved."""
    known = [*suite.TASK_PARTS, *suite.SUITE_PARTS]
    problems = []
    for task, tried in _by_task(records).items():
        if task not in lock.tasks:
            problems.append(f"{name}: {task} is not in version {lock.version} of the suite")
            continue
        approved = suite.get_task_hashes(lock, task)
        changed = {part for r in tried for part in suite.find_changes(approved, r.hashes, known)}
        if changed:
            problems.append(
                f"{name}: {task} was not tried with the approved version {lock.version} of the "
                f"suite, but with another: {', '.join(sorted(changed))}"
            )
    return problems


def compare_files(
    old_file: Path,
    new_file: Path,
    runs: tuple[str, str] | None = None,
    shared_only: bool = False,
    repository: Path = ROOT,
) -> Comparison:
    """How often each task has to be there comes from the committed lock."""
    old = _choose_run("old", read(old_file), runs and runs[0])
    new = _choose_run("new", read(new_file), runs and runs[1])
    if problems := _check_side("old", old) + _check_side("new", new):
        raise NotComparable(problems)
    approved = suite.read_committed(repository)
    if approved is None:
        raise NotComparable([f"{suite.LOCK} is not committed, so no suite is approved"])
    notes, locks = [], {}
    for name, records in (("old", old), ("new", new)):
        version = records[0].suite_version
        lock = suite.find_committed(repository, version)
        if lock:
            locks[name] = lock
            problems += _check_hashes(name, records, lock)
        elif version < approved.version and name == "old":
            notes.append(
                f"old: no commit here has version {version} of the suite, so it cannot be "
                "checked whether its tasks were the approved ones"
            )
        else:
            problems.append(f"{name}: no commit here has version {version} of the suite")
    if problems:
        raise NotComparable(problems)

    lock = locks["new"]
    homes = {task: name for name, entry in lock.datasets.items() for task in entry["tasks"]}
    datasets = sorted({homes[record.task] for record in new})
    notes.insert(0, f"datasets: {', '.join(datasets)}")
    if missing := sorted(set(lock.datasets) - set(datasets)):
        notes.insert(1, f"not measured by the new one: {', '.join(missing)}")
    groups = {task: {"dataset": home} for task, home in homes.items()}
    for task, kinds in suite.read_groups(repository).items():
        known = {kind: name for kind, name in kinds.items() if name != suite.NOTHING}
        groups[task] = groups.get(task, {}) | known
    trials = suite.get_trials(lock, datasets)
    found = compare(old, new, trials, shared_only=shared_only, groups=groups)
    return replace(found, notes=notes + found.notes)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--compare", nargs=2, type=Path, metavar=("OLD", "NEW"))
    what.add_argument("--sensitivity", action="store_true")
    parser.add_argument("--runs", metavar="A,B", help="the run of each side, with --compare")
    parser.add_argument("--shared-only", action="store_true", help="with --compare")
    parser.add_argument("--repository", type=Path, default=ROOT)
    parser.add_argument("--tasks", type=int, default=50, help="with --sensitivity")
    parser.add_argument("--trials", type=int, default=3, help="with --sensitivity")
    options = parser.parse_args(arguments)
    if options.sensitivity:
        if options.tasks < FEWEST_TASKS or options.trials < 1:
            parser.error(f"at least {FEWEST_TASKS} tasks and one trial")
        started = time.monotonic()
        print(show_sensitivity(options.tasks, options.trials))
        print(f"({time.monotonic() - started:.0f} s)")
        return 0
    runs = None
    if options.runs is not None:
        first, _, second = options.runs.partition(",")
        if not first or not second or "," in second:
            parser.error("--runs needs two names, as in --runs first,second")
        runs = first, second
    try:
        old, new = options.compare
        found = compare_files(old, new, runs, options.shared_only, options.repository)
    except (NotComparable, RecordError, suite.SuiteError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(describe(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
