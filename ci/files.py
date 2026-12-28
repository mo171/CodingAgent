"""Which files the guards look at: those that are committed or could be."""

from __future__ import annotations

from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent.parent


def list_files(*patterns: str, root: Path = ROOT) -> list[str]:
    """As git sees them. What .gitignore names is private and never read."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "-co", "--exclude-standard", "--", *patterns],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    names = sorted(set(filter(None, listed.split("\0"))))
    # A deleted file is listed until that is committed.
    return [name for name in names if (root / name).is_file()]
