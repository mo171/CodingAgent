"""Lint and types: nothing new, and what is known may only become less.

    python -m ci.findings              compare with ci/numbers.json
    python -m ci.findings --update     after repairing something
    python -m ci.findings --all        every finding, also the known ones
    python -m ci.findings --update --why "..."    after changing a rule or an exclusion

It needs ci/requirements.lock next to requirements.lock. The rules stand in pyproject.toml.
The numbers are per file and rule and not per line, because lines move. A comment that hides
a finding from a tool is counted as one itself.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tokenize

import tomli

from ci.files import ROOT, list_files
from ci.numbers import FILE, forget, judge, read, write

# Some code runs only on one of them, for example workspace/windows_job.py.
PLATFORMS = ("linux", "win32")
# Everything else is checked, also a package that nobody has thought of yet.
NOT_TYPED = (
    "tests/",  # stand-ins for real objects have other types on purpose
    "evals/tasks/",  # all called check.py, and they run inside other checkouts
    ".ai-agent/",  # an example of a tool of the user
)
# They would win over pyproject.toml without a word.
OTHER_SETTINGS = ("ruff.toml", ".ruff.toml", "mypy.ini", ".mypy.ini", "setup.cfg", ".coveragerc")
HIDING = {
    "hidden:noqa": re.compile(r"#.*\bnoqa\b", re.IGNORECASE),
    "hidden:type-ignore": re.compile(r"#.*\btype:\s*ignore"),
    "hidden:mypy": re.compile(r"#\s*mypy:"),
    "hidden:no-cover": re.compile(r"#.*\bpragma:\s*no\s*(cover|branch)"),
}
MYPY_LINE = re.compile(r"(?P<file>.+?):(?P<line>\d+): error: (?P<text>.*)  \[(?P<rule>[\w-]+)\]$")


@dataclass(frozen=True, order=True)
class Finding:
    file: str
    line: int
    rule: str
    text: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: {self.rule} {self.text}"


class ToolFailed(Exception):
    """It did not even look. That must not pass for "nothing found"."""


def _run(tool: str, arguments: list[str]) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(
        [sys.executable, "-m", tool, *arguments],
        cwd=ROOT,
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    # Both say 1 for findings, and something else when they cannot work.
    if done.returncode not in (0, 1) or "No module named" in done.stderr:
        raise ToolFailed(f"{tool} did not work:\n{done.stdout[-3000:]}{done.stderr[-3000:]}")
    return done


def run_ruff() -> list[Finding]:
    arguments = ["check", "--no-cache", "--output-format", "json", "--", *list_files("*.py")]
    return read_ruff(_run("ruff", arguments).stdout)


def read_ruff(printed: str) -> list[Finding]:
    return [
        Finding(
            _to_name(item["filename"]),
            item["location"]["row"],
            f"ruff:{item['code'] or 'syntax'}",
            item["message"],
        )
        for item in json.loads(printed)
    ]


def _to_name(path: str) -> str:
    path = path.replace("\\", "/")
    return path.removeprefix(ROOT.as_posix() + "/")


def run_mypy(platform: str) -> list[Finding]:
    files = [name for name in list_files("*.py") if not name.startswith(NOT_TYPED)]
    cache = f".mypy_cache/{platform}"
    done = _run("mypy", ["--platform", platform, "--cache-dir", cache, "--", *files])
    found = read_mypy(done.stdout)
    if done.returncode and not found:
        raise ToolFailed(f"mypy failed without a finding:\n{done.stdout}{done.stderr}")
    return found


def read_mypy(printed: str) -> list[Finding]:
    """One finding per line and rule: a wrong **options is reported once per parameter."""
    found: dict[tuple[str, int, str], Finding] = {}
    for line in printed.splitlines():
        if match := MYPY_LINE.match(line):
            file, number = _to_name(match["file"]), int(match["line"])
            rule = f"mypy:{match['rule']}"
            found.setdefault((file, number, rule), Finding(file, number, rule, match["text"]))
        elif ": error: " in line:
            raise ToolFailed(f"Not understood: {line}")
    return list(found.values())


def find_hiding(source: str, file: str) -> list[Finding]:
    """Comments that switch a tool off. In a text they do nothing."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
        comments = [(t.start[0], t.string) for t in tokens if t.type == tokenize.COMMENT]
    except (tokenize.TokenError, SyntaxError):
        comments = list(enumerate(source.splitlines(), 1))
    return [
        Finding(file, line, rule, "hides what a tool would say")
        for line, text in comments
        for rule, pattern in HIDING.items()
        if pattern.search(text)
    ]


def hash_settings(pyproject: str, lock: str) -> str:
    """Of everything that decides what is found, but not of comments."""
    tools = tomli.loads(pyproject).get("tool", {})
    versions = re.findall(r"(?m)^(?:ruff|mypy|coverage)==\S+", lock)
    wanted = [tools, versions, NOT_TYPED, PLATFORMS]
    return hashlib.sha256(json.dumps(wanted, sort_keys=True).encode()).hexdigest()


def check_settings(current: str, why: str | None, update: bool, file: Path = FILE) -> list[str]:
    """What is wrong with them. A new reason makes the findings start anew."""
    known = read("settings", file)
    if known is None and read("findings", file) is None:
        known, why = {}, why or "the first numbers"
    if known and known.get("hash") == current:
        return []
    if not (update and why and why.strip()):
        return ["Rules, exclusions or versions of ruff and mypy were changed. Say why, and commit "
                'it: python -m ci.findings --update --why "..."']
    write("settings", {"hash": current, "why": why.strip()}, file)
    if known != {}:
        forget("findings", file)
    return []


def collect() -> list[Finding]:
    if others := [n for n in list_files() if n.rpartition("/")[2] in OTHER_SETTINGS]:
        raise ToolFailed(f"The settings belong into pyproject.toml, not into {', '.join(others)}")
    with ThreadPoolExecutor() as pool:
        ruff = pool.submit(run_ruff)
        types = [pool.submit(run_mypy, platform) for platform in PLATFORMS]
        found = {(f.file, f.line, f.rule): f for job in (ruff, *types) for f in job.result()}
    hidden = [
        finding
        for name in list_files("*.py")
        for finding in find_hiding((ROOT / name).read_text("utf-8-sig", errors="replace"), name)
    ]
    return sorted([*found.values(), *hidden])


def check(found: list[Finding], update: bool = False, **where) -> tuple[bool, list[str]]:
    places = defaultdict(list)
    for finding in found:
        places[f"{finding.file} {finding.rule}"].append(str(finding))
    counts = Counter({key: len(lines) for key, lines in places.items()})
    return judge("findings", counts, places, update, **where)


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--why")
    options = parser.parse_args()
    current = hash_settings(
        (ROOT / "pyproject.toml").read_text("utf-8"),
        (ROOT / "ci" / "requirements.lock").read_text("utf-8"),
    )
    if wrong := check_settings(current, options.why, options.update):
        sys.exit("\n".join(wrong))
    try:
        found = collect()
    except ToolFailed as error:
        sys.exit(str(error))
    if options.all:
        print("\n".join(map(str, found)))
    good, lines = check(found, options.update)
    print("\n".join(lines))
    print(f"{len(found)} findings in {len({f.file for f in found})} files")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
