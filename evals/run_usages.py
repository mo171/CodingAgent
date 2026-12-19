"""Are the files named after a changed signature the ones that call the function?

    python evals/run_usages.py            # summary
    python evals/run_usages.py --details  # also every function with a missed caller

The tests of this repository run once, and every call from one file to another is
written down. That is the truth to compare with, without anybody's opinion in it. It is
not complete: a caller that no test reaches counts as a wrong answer here.

recall     the share of the real callers that is named
precision  the share of the named files that are real callers
"""

from collections import Counter
import os
from pathlib import Path
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from tools.search.outline import get_symbols
from tools.search.usages import CONSTRUCTORS, Project

Callers = dict[tuple[str, str], set[str]]  # (name, its file) -> files that call it


def trace_callers(files: set[str]) -> Callers:
    callers: Callers = {}
    known: dict[str, str | None] = {}

    def get_file(path: str) -> str | None:
        if path not in known:
            try:
                name = Path(path).resolve().relative_to(ROOT).as_posix()
            except (ValueError, OSError):
                name = ""
            known[path] = name if name in files else None
        return known[path]

    def on_call(frame, event, _) -> None:
        if event != "call" or frame.f_back is None:
            return
        callee = get_file(frame.f_code.co_filename)
        caller = get_file(frame.f_back.f_code.co_filename)
        if not callee or not caller or callee == caller or callee.startswith("tests/"):
            return
        # Only since Python 3.11: "Session.run", where co_name is just "run".
        parts = frame.f_code.co_qualname.split(".")
        if parts[-1] in CONSTRUCTORS and len(parts) > 1:
            parts.pop()
        if "<" not in "".join(parts) and not parts[-1].startswith("__"):
            callers.setdefault((parts[-1], callee), set()).add(caller)

    suite = unittest.defaultTestLoader.discover("tests", top_level_dir=".")
    threading.setprofile(on_call)
    sys.setprofile(on_call)
    try:
        with open(os.devnull, "w") as nowhere:
            unittest.TextTestRunner(stream=nowhere).run(suite)
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
    return callers


def main() -> None:
    project = Project(ROOT)
    project.files = [file for file in project.files if file.endswith(".py")]
    callers = trace_callers(set(project.files))
    definitions = Counter(
        name
        for file in project.files
        for name in {s.name for s in get_symbols(file, project.read(file)) or []}
    )

    rows: dict[tuple[str, str], list[tuple[float, float, int]]] = {}
    for (name, file), needed in sorted(callers.items()):
        usages = project.find_usages(name, file)
        likely = set(usages.likely) - {file}
        missed = needed - likely
        if missed and "--details" in sys.argv:
            print(f"{name} in {file}: missed {', '.join(sorted(missed))}")
        group = "one file" if definitions[name] == 1 else "several files"
        for what, named in (
            ("every file with the name", likely | set(usages.same_name)),
            ("likely", likely),
        ):
            hits = len(needed & named)
            score = hits / len(needed), hits / len(named) if named else 0.0, len(named)
            rows.setdefault((group, what), []).append(score)

    print(f"{'name defined in':16}{'named':28}{'names':>6}{'recall':>8}{'precision':>11}{'files':>7}")
    for (group, what), scores in sorted(rows.items()):
        recall, precision, count = (sum(v) / len(scores) for v in zip(*scores))
        print(
            f"{group:16}{what:28}{len(scores):>6}{recall:>8.2f}{precision:>11.2f}{count:>7.1f}"
        )


if __name__ == "__main__":
    main()
