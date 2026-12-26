"""Which commands prove something, and which ones a project has for that."""

from __future__ import annotations
from enum import Enum
import json
from pathlib import Path
import re
import sys

import tomli

from safety.commands import HARMLESS_REDIRECTS, is_safe_command
from workspace.command import get_shell

MAX_CHECKS = 6
# A folder below the project counts only if it looks like a project of its own.
PROJECT_FILES = (
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "setup.py",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
)

# These change or show something. That they worked proves nothing about the code.
NO_CHECK = re.compile(
    r"""^(
        git|cd|mkdir|md|rm|rmdir|rd|del|erase|cp|copy|xcopy|mv|move|ren|touch|ln|chmod|chown
        |set|export|source|start|kill|taskkill|curl|wget|sleep|timeout|true|exit
        |(\S*python[\d.]*(\.exe)?\s+-m\s+)?(pip|venv|ensurepip)|uv\s+(pip|sync|add|venv|lock)|poetry\s+(install|add|lock)
        |(npm|pnpm|yarn|bun)\s+(install|i|ci|add|remove|init)
        |(\S+\s+)?(black|isort|prettier|gofmt)|ruff\s+format|cargo\s+(fmt|add|new|init)
        |docker(\s+compose)?\s+(ps|images|logs|pull|stop|rm)
    )(\s|$)""",
    re.VERBOSE | re.IGNORECASE,
)
# Good enough: a wrong folder is noticed by what comes next.
CANNOT_FAIL = re.compile(r"^(cd|pushd|echo|set|export|source|true)(\s|$)", re.IGNORECASE)
ONLY_ASKS = re.compile(r"\s(--version|-V|--help|-h|/\?|--collect-only)\s*$")
# Every edit is checked for syntax errors already, so these say nothing new.
SYNTAX_MODULES = {"py_compile", "compileall", "tabnanny"}
SYNTAX_CODE = re.compile(r"\b(py_compile|compileall|ast\.parse)\b")
SYNTAX_OPTIONS = {
    "node": {"--check", "-c"},
    "bash": {"-n"},
    "sh": {"-n"},
    "zsh": {"-n"},
    "php": {"-l"},
    "ruby": {"-c"},
    "perl": {"-c"},
}
ASSIGNMENTS = re.compile(r"^(\w+=\S*\s+)+")
# After a pipe, these read everything and do not fail, so a failure came from before it.
PASSES_ON = re.compile(r"^(tail(?!.*\s-\w*f)|cat|tee|sort|wc|cut|tr|uniq)(\s|$)")
# These read everything too, but fail if they find nothing.
FILTERS = re.compile(r"^(grep|egrep)(?!.*\s(-\w*[qm]|--q|--si|--m))(\s|$)")
RUNNERS = re.compile(r"^(uv|poetry|pipenv|hatch)\s+run\s+|^(npx|bunx)\s+(--yes\s+)?")
NOT_FOUND = re.compile(
    r"is not recognized as an internal|command not found|No module named|: not found"
    r"|Missing script|cannot find the (path|file) specified",
    re.IGNORECASE,
)


class Proof(str, Enum):
    NONE = "none"  # not a check at all
    HIDDEN = "hidden"  # a check, but what follows it hides its exit code
    CLEAR = "clear"


def pipes_report_failures(command: str) -> bool:
    """Can the shell let the whole command fail if something before a pipe does? Not if
    a later part stops reading, such as `head`: that alone would look like a failure."""
    parts = split_command(command)
    after_pipe = [part for (_, joined), (part, _) in zip(parts, parts[1:]) if joined == "|"]
    return (
        get_shell().can_report_pipes
        and bool(after_pipe)
        and all(PASSES_ON.match(part) or FILTERS.match(part) for part in after_pipe)
    )


def read_command(command: str) -> tuple[Proof, set[str]]:
    """Can the exit code prove something, and which checks run?"""
    parts = split_command(command)
    names, hidden = set(), False
    pipes_report = "pipefail" in command or pipes_report_failures(command)
    for index, (part, _) in enumerate(parts):
        name = get_check_name(part)
        if name is None:
            continue
        names.add(name)
        after = {separator for _, separator in parts[index:-1]}
        if pipes_report:
            after.discard("|")
        hidden = hidden or bool(after - {"&&"})
    if not names:
        return Proof.NONE, names
    return (Proof.HIDDEN if hidden else Proof.CLEAR), names


def blames_check(command: str) -> bool:
    """If this command fails, was it a check? In "git stash && pytest" it may be the
    stash, and then pytest did not even run."""
    if read_command(command)[0] is not Proof.CLEAR:
        return False
    before = ""
    parts = split_command(command)
    for index, (part, after) in enumerate(parts):
        decides = before == "&&" or after == "&&" or index == len(parts) - 1
        cannot_fail = PASSES_ON if before == "|" else CANNOT_FAIL
        if decides and get_check_name(part) is None and not cannot_fail.match(part):
            return False
        before = after
    return True


def get_check_name(part: str) -> str | None:
    """A name for the check, the same for every way to call it. None for no check."""
    part = ASSIGNMENTS.sub("", part.strip())
    if not part or is_safe_command(part) or NO_CHECK.match(part) or ONLY_ASKS.search(part):
        return None
    part = RUNNERS.sub("", part)
    words = [word.strip("\"'") for word in re.findall(r"\"[^\"]*\"|'[^']*'|\S+", part)]
    program = re.split(r"[\\/]", words[0])[-1].lower().removesuffix(".exe")
    rest = words[1:]
    if rest and rest[0] in SYNTAX_OPTIONS.get(program, ()):
        return None
    if re.fullmatch(r"(python|py)[\d.]*", program):
        if "-m" in rest[:-1]:
            module = rest[rest.index("-m") + 1]
            return None if module in SYNTAX_MODULES else module
        if "-c" in rest and SYNTAX_CODE.search(part):
            return None
        script = next((word for word in rest if not word.startswith("-")), "")
        return "python -c" if "-c" in rest else f"python {script}".strip()
    if program in {"npm", "pnpm", "yarn", "bun", "cargo", "go", "make", "dotnet", "mvn"}:
        action = next((word for word in rest if word != "run" and word[0] != "-"), "")
        return f"{program} {action}".strip()
    return program


def split_command(command: str) -> list[tuple[str, str]]:
    """The single commands, each with what joins it to the next ("" for the last).
    What stands in quotes joins nothing."""
    command = HARMLESS_REDIRECTS.sub("", command)
    parts, current, quote, index = [], "", "", 0
    while index < len(command):
        character = command[index]
        pair = command[index : index + 2]
        if quote:
            quote = "" if character == quote else quote
        elif character in "\"'":
            quote = character
        elif pair in {"&&", "||"}:
            parts.append((current, pair))
            current = ""
            index += 2
            continue
        elif character in ";|&\n":
            parts.append((current, character))
            current = ""
            index += 1
            continue
        current += character
        index += 1
    parts.append((current, ""))
    return [(part.strip(), separator) for part, separator in parts if part.strip()]


# ── The checks of a project ───────────────────────────────


def find_checks(root: Path) -> list[str]:
    """Commands that this project seems to be tested with. Guesses, so that the model
    does not have to search. Looks at the folder and those directly below."""
    checks = _find_in(root)
    try:
        folders = sorted(f for f in root.iterdir() if f.is_dir() and f.name[0] not in "._")
    except OSError:
        folders = []
    for folder in folders[:30]:
        if not any((folder / name).is_file() for name in PROJECT_FILES):
            continue
        checks += [f"cd {folder.name} && {check}" for check in _find_in(folder)]
    return checks[:MAX_CHECKS]


def _find_in(folder: Path) -> list[str]:
    checks = _find_node(folder) + _find_python(folder)
    if (folder / "Cargo.toml").is_file():
        checks.append("cargo test")
    if (folder / "go.mod").is_file():
        checks.append("go test ./...")
    if (folder / "pom.xml").is_file():
        checks.append("mvn -q test")
    if any(folder.glob("*.sln")):
        checks.append("dotnet test")
    if not checks:
        targets = set(re.findall(r"^([\w-]+)\s*:(?!=)", _read(folder / "Makefile"), re.M))
        checks += [f"make {name}" for name in ("test", "check", "lint") if name in targets]
    return checks


def _find_node(folder: Path) -> list[str]:
    try:
        scripts = json.loads(_read(folder / "package.json") or "{}").get("scripts") or {}
    except (ValueError, AttributeError):
        return []
    program = "npm"
    for file, name in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun")):
        if (folder / file).is_file():
            program = name
    return [
        f"{program} run {name}"
        for name in ("test", "typecheck", "lint", "build")
        if isinstance(scripts.get(name), str) and "no test specified" not in scripts[name]
    ]


def _find_python(folder: Path) -> list[str]:
    settings = _read(folder / "pyproject.toml")
    try:
        tools = tomli.loads(settings).get("tool", {})
    except (tomli.TOMLDecodeError, AttributeError):
        tools = {}
    needs = settings + "".join(_read(file) for file in folder.glob("requirements*.txt"))
    python = _find_interpreter(folder)
    test_files = any(folder.glob("tests/test_*.py")) or any(folder.glob("test_*.py"))

    checks = []
    if (
        "pytest" in tools
        or (folder / "pytest.ini").is_file()
        or (folder / "conftest.py").is_file()
        or (folder / "tests" / "conftest.py").is_file()
        or (test_files and re.search(r"\bpytest\b", needs))
    ):
        checks.append(f"{python} -m pytest")
    elif test_files:
        checks.append(f"{python} -m unittest")
    if "ruff" in tools or (folder / "ruff.toml").is_file():
        checks.append(f"{python} -m ruff check .")
    if "mypy" in tools or (folder / "mypy.ini").is_file():
        checks.append(f"{python} -m mypy .")
    return checks


def _find_interpreter(folder: Path) -> str:
    for name in (".venv", "venv"):
        inner = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        if (folder / name / inner).is_file():
            path = f"{name}/{inner}"
            return path if get_shell().posix else path.replace("/", "\\")
    return "python"


def _read(file: Path) -> str:
    try:
        return file.read_text("utf-8", errors="replace")
    except OSError:
        return ""
