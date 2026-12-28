"""The committed numbers of the guards, ci/numbers.json. They may only get better.

    python -m ci.numbers --base origin/main    did a change make any of them worse?

"findings" and "copies" count what is wrong, so they may only go down. "coverage" may
only go up. "settings" holds a hash of the rules and exclusions of ruff and mypy and why
they were changed last. A guard fails when a number is worse than the committed one, and also when it
is better: the progress is then committed as well and cannot be lost again.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FILE = Path(__file__).with_name("numbers.json")
MOST_VERSIONS = 50


def read(name: str, file: Path = FILE) -> dict[str, Any] | None:
    """None if this guard has no numbers yet."""
    if not file.exists():
        return None
    return json.loads(file.read_text("utf-8")).get(name)


def write(name: str, numbers: dict[str, Any], file: Path = FILE) -> None:
    everything = json.loads(file.read_text("utf-8")) if file.exists() else {}
    everything[name] = dict(sorted(numbers.items()))
    text = json.dumps(dict(sorted(everything.items())), indent=2) + "\n"
    file.write_text(text, encoding="utf-8", newline="\n")


def forget(name: str, file: Path = FILE) -> None:
    everything = json.loads(file.read_text("utf-8"))
    everything.pop(name, None)
    file.write_text(json.dumps(everything, indent=2) + "\n", encoding="utf-8", newline="\n")


def compare(
    found: dict[str, int], committed: dict[str, int]
) -> tuple[dict[str, str], dict[str, str]]:
    """What went up and what went down, as {name: "2, committed 1"}."""
    more: dict[str, str] = {}
    fewer: dict[str, str] = {}
    for name in sorted({*found, *committed}):
        now, before = found.get(name, 0), committed.get(name, 0)
        if now != before:
            (more if now > before else fewer)[name] = f"{now}, committed {before}"
    return more, fewer


def judge(
    name: str,
    found: dict[str, int],
    places: dict[str, list[str]],
    update: bool,
    file: Path = FILE,
) -> tuple[bool, list[str]]:
    """For guards that count what is wrong. `places` says where, for the message."""
    command = f"python -m ci.{name} --update"
    committed = read(name, file)
    if committed is None:
        if not update:
            return False, [f"No numbers yet. Commit them with: {command}"]
        write(name, found, file)
        return True, [f"Written for the first time: {sum(found.values())}"]

    more, fewer = compare(found, committed)
    lines = []
    for key, change in more.items():
        lines.append(f"NEW {key}: {change}")
        lines += [f"    {place}" for place in places.get(key, [])]
    if update and fewer:
        lower = {key: min(count, found.get(key, 0)) for key, count in committed.items()}
        write(name, {key: count for key, count in lower.items() if count}, file)
        lines.append(f"Updated: {len(fewer)} numbers went down.")
        fewer = {}
    for key, change in fewer.items():
        lines.append(f"BETTER {key}: {change}")
    if fewer:
        lines.append(f"Keep the progress. Run and commit: {command}")
    if more:
        lines.append("The numbers may only go down, --update does not raise them.")
    return not more and not fewer, lines


def find_worse(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Files get renamed and split, so what counts is the sum over all files."""
    worse = []
    changed = old.get("settings") and _get_hash(old) != _get_hash(new)
    if changed and not says_why(old, new):
        worse.append("settings: other rules or exclusions than before, and no reason for it")
    for guard in ("findings", "copies"):
        if guard not in old or (guard == "findings" and changed):
            continue  # other rules find other things, and main() says so
        before, now = _sum_up(old[guard]), _sum_up(new.get(guard, {}))
        worse += [
            f"{guard}: {kind} went from {before[kind]} to {count}"
            for kind, count in now.items()
            if count > before[kind]
        ]
    floors = new.get("coverage", {})
    for file, floor in old.get("coverage", {}).items():
        if floors.get(file, 0) < floor and (ROOT / file).exists():
            worse.append(f"coverage: {file} went from {floor} to {floors.get(file, 0)}")
    return worse


def _get_hash(numbers: dict[str, Any]) -> str | None:
    return numbers.get("settings", {}).get("hash")


def says_why(old: dict[str, Any], new: dict[str, Any]) -> str:
    """The reason for other settings, if it is a new one."""
    why = new.get("settings", {}).get("why", "").strip()
    return "" if why == old.get("settings", {}).get("why") else why


def get_best(versions: list[dict[str, Any]]) -> dict[str, Any]:
    """The best of each number, the newest version first. One bad commit on main must not
    become the measure. Numbers from other settings say nothing about these."""
    alike = [v for v in versions if _get_hash(v) == _get_hash(versions[0])]
    best: dict[str, Any] = {"settings": versions[0].get("settings", {})}
    for guard in ("findings", "copies"):
        sums = [_sum_up(v[guard]) for v in alike if guard in v]
        if sums:
            best[guard] = {kind: min(s[kind] for s in sums) for kind in set().union(*sums)}
    floors = [v["coverage"] for v in versions if "coverage" in v]
    best["coverage"] = {
        file: max(f.get(file, 0) for f in floors) for file in set().union(*floors)
    }
    return best


def _sum_up(numbers: dict[str, int]) -> Counter[str]:
    """"agent/run.py mypy:misc" counts for "mypy:misc", and copies all together."""
    total: Counter[str] = Counter()
    for name, count in numbers.items():
        total[name.rpartition(" ")[2] if ":" in name else "all"] += count
    return total


def read_base(commit: str, root: Path = ROOT) -> dict[str, Any] | None:
    """The best numbers up to this commit. None if there never were any."""
    name = FILE.relative_to(ROOT).as_posix()

    def git(*arguments: str) -> str:
        done = subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)
        return done.stdout.decode("utf-8")

    changes = git("rev-list", "--first-parent", f"-{MOST_VERSIONS}", commit, "--", name)
    versions = [
        json.loads(git("show", f"{change}:{name}"))
        for change in changes.split()
        if git("ls-tree", "--name-only", change, "--", name).strip()
    ]
    return get_best(versions) if versions else None


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--base", required=True, help="the commit to compare with")
    options = parser.parse_args()
    old = read_base(options.base)
    if old is None:
        print(f"{options.base} has no {FILE.name} yet, so there is nothing to compare.")
        return
    if not FILE.exists():
        sys.exit(f"{FILE.name} is gone")
    new = json.loads(FILE.read_text("utf-8"))
    if _get_hash(old) != _get_hash(new):
        print(f"OTHER SETTINGS, so the findings are not compared. Why: {says_why(old, new)}")
    worse = find_worse(old, new)
    print("\n".join(worse) or "No committed number got worse.")
    sys.exit(1 if worse else 0)


if __name__ == "__main__":
    main()
