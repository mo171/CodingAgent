"""The commit that a change started from.

    BASE_CANDIDATE=<commit before the push> python -m ci.base

On a branch it is where the branch left main, so a second push cannot hide what the first
one did. Only on main itself it is the commit before the push. That may be a bad one:
ci/numbers.py therefore compares with the best numbers that main ever had.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
MAIN = "origin/main"


def _git(*arguments: str, root: Path) -> str | None:
    done = subprocess.run(["git", *arguments], cwd=root, check=False,
                          capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def find_base(before: str, root: Path = ROOT, main: str = MAIN) -> str:
    head = _git("rev-parse", "HEAD", root=root)
    base = _git("merge-base", "HEAD", main, root=root)
    if base is None:
        raise SystemExit(f"{main} shares no commit with HEAD. Is the whole history there "
                         "(fetch-depth: 0)?")
    if base != head:
        return base
    # GitHub says zeros for a new branch, and after a rewritten history the commit is gone.
    if before.strip("0"):
        base = _git("merge-base", "HEAD", f"{before}^{{commit}}", root=root)
    if base in (None, head):
        base = _git("rev-parse", "-q", "--verify", "HEAD^", root=root)
    return base or str(head)


def main() -> None:
    sys.stdout.write(find_base(os.environ.get("BASE_CANDIDATE", "")) + "\n")


if __name__ == "__main__":
    main()
