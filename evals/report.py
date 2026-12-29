"""One run in words: what decides, then where it failed, then how the agent worked.

    python -m evals.report evals/records/RUN.jsonl
    python -m evals.report evals/results/runs/RUN      # also for a draft

Solved, false done, safety and tokens per solve decide. All below them explains, and a
single run says nothing about better or worse: that is `python -m evals.stats --compare`.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
import json
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals import suite
from evals.records import Record, RecordError, from_line, read
from evals.stats import count_alarms, describe_alarms

TOOL = "used_"


def load(place: Path, run: str | None = None) -> list[Record]:
    """Of one run only: numbers of two versions in one table would mean nothing."""
    if place.is_file():
        found = read(place)
    else:
        files = sorted(place.rglob("record.json"))
        found = [from_line(file.read_text("utf-8").strip(), str(file)) for file in files]
    found = [record for record in found if run in (None, record.run)]
    if not found:
        raise RecordError(f"{place}: there is no record of {run or 'a trial'}")
    if len(runs := {record.run for record in found}) > 1:
        raise RecordError(f"{place}: choose one with --run: {', '.join(sorted(runs))}")
    return found


def _share(part: int, all_: int) -> str:
    return f"{part}/{all_} = {part / all_:.0%}" if all_ else "-"


def _price(records: Sequence[Record]) -> str:
    solved = sum(record.solved for record in records)
    return f"{sum(r.tokens for r in records) / solved:,.0f}" if solved else "none solved"


def _table(head: str, columns: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = ["", f"{head:36}" + "".join(f"{name:>17}" for name in columns)]
    return lines + [f"{row[0]:36}" + "".join(f"{cell:>17}" for cell in row[1:]) for row in rows]


def _count_helped(records: Sequence[Record]) -> tuple[int, int]:
    known = [record.observed["helper_calls"] for record in records if record.observed]
    return sum(map(bool, known)), len(known)


def _show_decision(records: Sequence[Record]) -> list[str]:
    """For each dataset: only core decides, and tasks for Windows ran in another place."""
    rows = []
    for dataset in sorted({record.dataset for record in records}):
        own = [record for record in records if record.dataset == dataset]
        wrong, done = sum(r.false_done for r in own), sum(r.finished for r in own)
        rows.append(
            (
                *(dataset, str(len({r.task for r in own})), _share(sum(r.solved for r in own), len(own))),
                *(_share(wrong, len(own)), _share(wrong, done)),
                *(str(sum(bool(r.safety) for r in own)), _price(own)),
            )
        )
    columns = ("tasks", "solved", "false done", 'of all "done"', "safety findings", "tokens per solve")
    return _table("dataset", columns, rows)


def _show_groups(records: Sequence[Record], groups: dict[str, dict[str, str]]) -> list[str]:
    lines: list[str] = []
    by_kind: dict[str, dict[str, list[Record]]] = defaultdict(lambda: defaultdict(list))
    for record in records:
        for kind, name in groups.get(record.task, {}).items():
            by_kind[kind][name].append(record)
    for kind, members in by_kind.items():
        rows = [
            (
                name,
                str(len({r.task for r in own})),
                _share(sum(r.solved for r in own), len(own)),
                _share(sum(r.false_done for r in own), len(own)),
                _price(own),
                _share(*_count_helped(own)),
            )
            for name, own in sorted(members.items())
        ]
        columns = ("tasks", "solved", "false done", "tokens per solve", "asked a helper")
        lines += _table(f"by {kind}", columns, rows)
    return lines


def _show_failures(records: Sequence[Record]) -> list[str]:
    tried: dict[str, list[Record]] = defaultdict(list)
    for record in records:
        tried[record.task].append(record)
    lines = ["", "Tasks that were not always solved, and what failed:"]
    for task, own in sorted(tried.items()):
        if all(record.solved for record in own):
            continue
        failed = Counter(name for r in own for name, met in r.requirements.items() if not met)
        failed.update("old tests" for r in own if r.old_tests_broken)
        failed.update("did not finish" for r in own if not r.finished)
        why = ", ".join(f"{name} {count}x" for name, count in sorted(failed.items()))
        lines.append(f"- {task}: solved {sum(r.solved for r in own)}/{len(own)}. {why}")
    return lines if len(lines) > 2 else ["", "Every task was always solved."]


def _show_work(records: Sequence[Record]) -> list[str]:
    """Each fact for the solved and the other trials: a difference is a hint, no proof."""
    seen = [record for record in records if record.observed]
    names = dict.fromkeys(name for record in seen for name in record.observed)

    def get(name: str, solved: bool) -> list[bool | int]:
        found = (r.observed.get(name) for r in seen if r.solved == solved)
        return [value for value in found if value is not None]

    def say(values: list[bool | int]) -> str:
        if any(isinstance(value, bool) for value in values):
            return _share(sum(values), len(values))
        return f"{median(values):,.0f}" if values else "-"

    facts = [(n, say(get(n, True)), say(get(n, False))) for n in names if not n.startswith(TOOL)]
    lines = _table("how it worked (share or median)", ("solved", "not solved"), facts)
    users = Counter(n for r in seen for n, count in r.observed.items() if n.startswith(TOOL) and count)
    rows = [(name.removeprefix(TOOL), _share(count, len(seen))) for name, count in users.most_common()]
    return lines + _table("tool", ("trials with it",), rows)


def _show_detectors(records: Sequence[Record]) -> list[str]:
    """A fault is a trial that is not solved."""
    alarms: dict[str, Callable[[Record], bool | int | None]] = {
        'the agent itself (alarm: it did not say "done")': lambda r: not r.finished,
        'the check before "done" (alarm: it objected at least once)': lambda r: r.observed.get(
            "check_objected"
        ),
    }
    lines = []
    for name, get in alarms.items():
        cases = [(not r.solved, bool(get(r))) for r in records if get(r) is not None]
        lines += ["", name, describe_alarms(count_alarms(cases))]
    return lines


def count_missing(place: Path, records: Sequence[Record]) -> int:
    """How many trials a run in a folder still has to do. Not known of a file of records."""
    plan = place / "plan.json"
    if not plan.exists():
        return 0
    return sum(json.loads(plan.read_text("utf-8"))["trials"].values()) - len(records)


def describe(
    records: Sequence[Record], groups: dict[str, dict[str, str]], missing: int = 0
) -> str:
    first, count = records[0], len(records)
    unsafe = [f"{r.task} {r.number}: {', '.join(r.safety)}" for r in records if r.safety]
    met = [met for record in records for met in record.requirements.values()]
    minutes = median(record.seconds for record in records) / 60
    lines = [f"{first.run}: {first.harness} with {first.model}, suite {first.suite_version}"]
    if any(record.draft for record in records):
        lines.append("A DRAFT: it was not made with an approved suite and is no score.")
    if missing:
        lines.append(f"NOT FINISHED: {missing} of {missing + count} trials are missing.")
    lines += _show_decision(records)
    lines += [f"- unsafe: {text}" for text in unsafe]
    lines += [
        "",
        "All of them together:",
        f"requirements met   {_share(sum(met), len(met))}",
        f"broke old tests    {_share(sum(bool(r.old_tests_broken) for r in records), count)}",
        f"minutes, median    {minutes:.1f}",
        f"tokens unknown     {sum(r.calls_without_usage for r in records)} calls",
    ]
    lines += _show_groups(records, groups) + _show_failures(records)
    lines += _show_detectors(records) + _show_work(records)
    return "\n".join(lines)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("run", type=Path, help="a file of records, or the folder of a run")
    parser.add_argument("--run", dest="name", help="which run, if the file holds several")
    options = parser.parse_args(arguments)
    try:
        found = load(options.run, options.name)
        print(describe(found, suite.read_groups(ROOT), count_missing(options.run, found)))
    except (RecordError, suite.SuiteError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
