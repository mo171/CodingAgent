"""Every committed number at once: findings, copies and coverage.

    python -m ci.refresh

As long as no commit has ci/numbers.json, it starts from nothing. After that the numbers
only get better, as with the command of each guard: it fails when one would get worse.
"""

from __future__ import annotations

import subprocess
import sys

from ci.numbers import FILE, ROOT, read_base

COMMANDS = (
    ("ci.findings", "--update"),
    ("ci.copies", "--update"),
    ("ci.parser_coverage", "--raise"),
)


def main() -> None:
    if read_base("HEAD") is None:
        print("No commit has the numbers yet: starting from nothing.", flush=True)
        FILE.unlink(missing_ok=True)
    failed = []
    for module, option in COMMANDS:
        print(f"\n$ python -m {module} {option}", flush=True)
        if subprocess.run([sys.executable, "-m", module, option], cwd=ROOT, check=False).returncode:
            failed.append(module)
    if failed:
        sys.exit(f"Not in order: {', '.join(failed)}")


if __name__ == "__main__":
    main()
