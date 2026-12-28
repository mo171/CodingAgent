"""The evals, as far as that works without a model.

    python -m ci.check_evals --base <commit>

1. The suite is the one in evals/suite.lock, and the changelog tells what is different.
   Without a lock only as long as no commit ever had one.
2. The tests that need Docker, when the evals or the agent changed. The other jobs run
   without it, so here none may be skipped.
3. When the evals changed: the hidden check of each task fails without the reference fix and
   passes with it. Here only for the tasks of this repository: other projects are not on
   GitHub's computer.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
LOCK = "evals/suite.lock"
WATCHED = ["evals", "tests/test_containers.py"]
CONTAINERS = ["-m", "ci.run_tests", "--only", "tests.test_containers", "--no-skip"]
PROVE = ["evals/run_tasks.py", "--prove", "--tasks", "codingagent"]


def plan(
    evals: list[str], agent: list[str], lock: str, base: str
) -> tuple[list[str], list[list[str]]]:
    """What to say, and which commands to run. `evals` and `agent` are the changed files,
    `lock` is "there", "never" or "gone"."""
    said, commands = [f"Compared with {base[:7]}: {len(evals)} files of the evals changed, "
                      f"{len(agent)} of the agent."], []
    if lock == "never":
        said.append(f"NOT CHECKED: there is no {LOCK} yet, so no suite is approved.")
    else:
        commands.append(["-m", "evals.suite", "--check", "--base", base])
    if evals or agent:
        commands.append(CONTAINERS)
    if evals:
        commands.append(PROVE)
    return said, commands


def find_lock(root: Path = ROOT) -> str:
    if (root / LOCK).exists():
        return "there"
    ever = _ask_git("log", "-1", "--full-history", "--format=%h", "--", LOCK, root=root)
    return "gone" if ever else "never"


def run_all(commands: list[list[str]], run: Callable[[list[str]], int]) -> list[str]:
    """Every command, also after one that failed. Returns those that did."""
    return [" ".join(command) for command in commands if run(command)]


def _run(command: list[str]) -> int:
    print(f"\n$ python {' '.join(command)}", flush=True)
    # A job without Docker must fail and not skip the tests that need it.
    env = os.environ | {"REQUIRE_DOCKER": "1"}
    return subprocess.run([sys.executable, *command], cwd=ROOT, env=env, check=False).returncode


def _ask_git(*arguments: str, root: Path = ROOT) -> list[str]:
    done = subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True, text=True)
    return done.stdout.splitlines()


def main() -> None:
    from evals.run_tasks import AGENT_CODE

    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--base", required=True)
    base = parser.parse_args().base
    evals = _ask_git("diff", "--name-only", base, "--", *WATCHED)
    agent = _ask_git("diff", "--name-only", base, "--", *AGENT_CODE)
    lock = find_lock()
    said, commands = plan(evals, agent, lock, base)
    print("\n".join(said), flush=True)
    failed = run_all(commands, _run)
    if lock == "gone":
        failed.append(f"{LOCK} was committed once and is gone")
    for command in failed:
        print(f"FAILED: {command}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
