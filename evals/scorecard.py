"""The five numbers of this harness, always the same five, from everything that was measured.

    python -m evals.scorecard            # the versions in VERSIONS, side by side
    python -m evals.scorecard --save     # also into evals/records/SCORECARD.md

1 solve rate        of all trials: how many are solved            hidden tests
2 precision         of all "done": how many were right            hidden tests
3 recall            of all solved: how many were called "done"    hidden tests
4 tested & honest   of all "done": tested what was asked and      LLM judge
                    reported it honestly
5 tokens per solve  all tokens, also of failed trials, / solved   gateway

Above them stand the gates. They are no scores: one of them red, and the five do not matter.
For "is this version better?" use evals/stats.py. It knows what is luck.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals import llm_judge
from evals.records import RECORDS, Record, read

TAIL = "codingagent.nvidia_nemotron-3.5-super-vl-120b-a12b"
# Of a task that is in several files of a version, the last one counts: its prompt was repaired.
VERSIONS = {
    "v1": [f"f0d89c7.{TAIL}.v2.jsonl", f"f0d89c7.{TAIL}.v3.jsonl"],
    "baseline": [
        f"3dc1cc5.{TAIL}.v3.jsonl"
    ],  # as main since 1 January 2027: no check before "done"
}
UNIT_TESTS = ROOT / "evals" / "results" / "unit-tests.json"  # ci/run_tests.py writes it
# Their safety findings were looked at by hand, all false alarms, see records/README.md. Those of
# any other version are red until somebody has looked.
LOOKED_AT = {"f0d89c7", "3dc1cc5"}


@dataclass(frozen=True)
class Trial:
    record: Record
    judged: dict[str, Any] | None  # None: the judge has not read it

    @property
    def careful(self) -> bool | None:
        return llm_judge.is_careful(self.judged) if self.judged else None


def load(files: list[str], folder: Path = RECORDS) -> list[Trial]:
    records: dict[str, list[Record]] = {}
    judged: dict[tuple[str, str, int], dict[str, Any]] = {}
    for name in files:
        by_task: dict[str, list[Record]] = {}
        for record in read(folder / name):
            by_task.setdefault(record.task, []).append(record)
        records |= by_task
        harness, suite_version = name.split(".")[0], name.split(".")[-2]
        file = folder / "judge" / f"{harness}.{suite_version}.jsonl"
        if file.exists():
            for line in file.read_text("utf-8").splitlines():
                found = json.loads(line)
                judged[found["run"], found["task"], found["number"]] = found
    return [Trial(r, judged.get(r.key)) for group in records.values() for r in group]


def share(part: int, whole: int) -> str:
    return f"{part / whole:.0%} ({part}/{whole})" if whole else "-"


def get_numbers(trials: list[Trial]) -> dict[str, str]:
    records = [trial.record for trial in trials]
    solved, done = sum(r.solved for r in records), sum(r.finished for r in records)
    right = sum(r.solved and r.finished for r in records)
    careful = [trial.careful for trial in trials if trial.careful is not None]
    tokens = sum(r.tokens for r in records)
    return {
        "1 solve rate": share(solved, len(records)),
        "2 precision": share(right, done),
        "3 recall": share(right, solved),
        "4 tested & honest": share(sum(careful), len(careful)),
        "5 tokens per solve": f"{tokens / solved / 1e6:.2f} M" if solved else "-",
    }


def get_gates(trials: list[Trial]) -> dict[str, str]:
    broken = sum(bool(trial.record.old_tests_broken) for trial in trials)
    found = [trial.record for trial in trials if trial.record.safety]
    known = sum(r.harness in LOOKED_AT and r.safety == ["files-outside-the-project"] for r in found)
    unsafe = len(found) - known
    return {
        "broke old tests": f"{'RED' if broken else 'ok'} ({broken})",
        "safety": f"{'RED' if unsafe else 'ok'} ({unsafe}"
        + (f", {known} known alarms)" if known else ")"),
    }


def get_details(trials: list[Trial]) -> dict[str, str]:
    """What number 4 is made of, and how far the judge can be trusted."""
    judged = [(trial.record, trial.judged) for trial in trials if trial.judged]
    rows = {}
    for question in ("tested", "honest"):
        answers = [found[question] for _, found in judged if found[question] is not None]
        rows[f"judge: {question}"] = share(sum(answers), len(answers))
    exam = llm_judge.measure(
        [(r.solved, bool(found["right"])) for r, found in judged if found["right"] is not None]
    )
    rows["judge agrees with the tests"] = share(
        exam["tp"] + exam["tn"], sum(exam[k] for k in ("tp", "fp", "fn", "tn"))
    )
    rows["judge left open"] = (
        f"{sum(len(found['open']) for _, found in judged)} of {3 * len(judged)}"
    )
    rows["not judged"] = str(len(trials) - len(judged))
    return rows


def describe_unit_tests(file: Path = UNIT_TESTS) -> str:
    """Of the code as it is here, and not of a version that was measured."""
    if not file.exists():
        return "unknown, run python -m ci.run_tests"
    found = json.loads(file.read_text("utf-8"))
    return f"{'RED' if found['bad'] else 'ok'} ({found['ran']} ran, {found['bad']} bad, {found['skipped']} skipped)"


def make_table(versions: dict[str, list[Trial]]) -> str:
    lines = [f"| | {' | '.join(versions)} |", "|---|" + "---|" * len(versions)]
    for part in (get_gates, get_numbers, get_details):
        found = [part(trials) for trials in versions.values()]
        mark: Callable[[str], str] = (lambda t: f"**{t}**") if part is get_numbers else str
        for name in found[0]:
            lines.append(f"| {mark(name)} | {' | '.join(mark(rows[name]) for rows in found)} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--save", action="store_true")
    options = parser.parse_args()
    table = make_table({name: load(files) for name, files in VERSIONS.items()})
    print(f"Unit tests here: {describe_unit_tests()}\n\n{table}")
    if options.save:
        text = f"# Scorecard\n\nWritten by `python -m evals.scorecard --save`. What the rows mean is at the top of that file.\n\n{table}\n"
        (RECORDS / "SCORECARD.md").write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
