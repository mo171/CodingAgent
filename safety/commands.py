"""What can be said about a shell command from its text.

These lists save questions. They are not a wall: `python -c "..."` can do anything, so
whatever is not known to be harmless needs a question. Only a container is a wall.
"""

from __future__ import annotations
from pathlib import Path
import re
import shlex
import sys

# Where a command name can begin: the start, after a separator, or after sudo.
# An optional folder covers forms such as /sbin/shutdown.
COMMAND_START = r"(?:^|[;&|(`]|\bsudo\s)\s*(?:\S*/)?"
# A whole drive, or everything of a user, for the Windows commands.
WINDOWS_ROOT = r"[\"']?([a-z]:[\\/]?(\*\S*)?|[\\/]|%(userprofile|systemroot|systemdrive)%[\\/]?)[\"']?(\s|$)"

RECURSIVE_RM = r"(?<![\w-])rm\b(?=[^;&|]*\s(-[a-z]*r[a-z]*|--recursive)\b)[^;&|]*\s[\"']?"

# These can destroy the system. No mode allows them.
FORBIDDEN_PATTERNS = [
    RECURSIVE_RM + r"(/|~/?|/\*|\$HOME/?)[\"']?(\s|$)",
    COMMAND_START + r"(rd|rmdir|del|erase)\b(?=[^&|]*\s/s\b)[^&|]*\s" + WINDOWS_ROOT,
    r"\b(remove-item|ri)\b(?=[^;|]*\s-r)[^;|]*\s" + WINDOWS_ROOT,
    r"\bdd\s+if=",
    COMMAND_START + r"(mkfs(\.\w+)?|fdisk|parted|diskpart)\b",
    COMMAND_START + r"format\s+[a-z]:",
    COMMAND_START + r"(shutdown|reboot|halt|poweroff)(\.exe)?\b(?!\.)",
    COMMAND_START + r"init\s+[06]\b",
    r"chmod\s+(-R\s+)?777\s+[/~]",
    r":\(\)\s*\{\s*:\|:&\s*\}\s*;",  # fork bomb
]

# These can do great damage. Only the mode that allows everything lets them run.
DANGEROUS_PATTERNS = [
    RECURSIVE_RM + r"([/~*]|\$HOME)",
    COMMAND_START + r"rmdir\s+[/~](?![sq]\b)",
    r"chown\s+-R\s+.*\s+[/~]",
    r"\bnc\s+-l",
    r"\bnetcat\s+-l",
    r"\b(curl|wget)\s+.*\|\s*(bash|sh)\b",
]

# Commands that only show something. They describe how a single command starts.
# is_safe_command() makes sure nothing else is attached to it.
SAFE_PATTERNS = [
    # Information commands
    r"^(ls|dir|pwd|cd|echo|cat|type|head|tail|less|more|wc)(\s|$)",
    r"^(find|locate|which|where|whereis|file|stat)(\s|$)",
    # Development tools (read-only)
    r"^git\s+(status|log|diff|show)(\s|$)",
    r"^git\s+(branch|remote|tag)(\s+(-v|-vv|-a|-r|-l|--list|--all|--verbose))*\s*$",
    r"^(npm|yarn|pnpm)\s+(list|ls|outdated)(\s|$)",
    r"^pip\s+(list|show|freeze)(\s|$)",
    r"^cargo\s+(tree|search)(\s|$)",
    # Text processing (usually safe)
    r"^(grep|findstr|cut|tr|diff|comm)(\s|$)",
    r"^sort(?!.*\s[-/]o)(\s|$)",
    r"^uniq(\s+-\S+)*\s*$",
    r"^sed\s+-n\s+[\"']?\d+(,\d+)?p[\"']?(\s+[^-\s]\S*)*\s*$",
    # System info
    r"^(date|cal|uptime|whoami|id|groups|hostname|uname)(\s|$)",
    r"^(env|printenv|set)$",
    # Process info
    r"^(ps|top|htop|pgrep)(\s|$)",
]

# These join several commands. Every one of them is checked on its own.
COMMAND_SEPARATORS = re.compile(r"&&|\|\||[;|\n]")

# Anything else that can hide a command or write to a file.
SHELL_OPERATORS = re.compile(r"[&<>`\r]|\$\(")

# Throwing output away, or merging errors into it, changes nothing.
HARMLESS_REDIRECTS = re.compile(r"\d?>\s*(/dev/null|nul)\b|\d>&\d", re.IGNORECASE)

# Options that make a normally read-only command change or run something.
WRITE_OPTIONS = re.compile(
    r"\s(-delete|-exec|-execdir|-ok|-okdir|-fprint\w*|-fls|--output)\b",
    re.IGNORECASE,
)

# A variable could stand for any path.
VARIABLE = re.compile(r"\$\{?\w|%[A-Za-z_]\w+%")
WINDOWS_OPTION = re.compile(r"^/[A-Za-z?]{1,2}(:.*)?$")


def is_forbidden_command(command: str) -> bool:
    return any(re.search(p, command, re.IGNORECASE) for p in FORBIDDEN_PATTERNS)


def is_dangerous_command(command: str) -> bool:
    return is_forbidden_command(command) or any(
        re.search(p, command, re.IGNORECASE) for p in DANGEROUS_PATTERNS
    )


def is_safe_command(command: str) -> bool:
    """Does it only show something? Which files it shows is another question."""
    parts = _split(command)
    if any(SHELL_OPERATORS.search(p) or WRITE_OPTIONS.search(p) for p in parts):
        return False
    return all(
        any(re.search(pattern, part, re.IGNORECASE) for pattern in SAFE_PATTERNS)
        for part in parts
    )


def find_paths(command: str, cwd: Path) -> list[Path] | None:
    """The files and folders a safe command names. None if that cannot be told."""
    paths = []
    for part in _split(command):
        if VARIABLE.search(part):
            return None
        try:
            # Without this, "\" would vanish from Windows paths.
            words = shlex.split(part, posix=sys.platform != "win32")
        except ValueError:
            return None
        for word in words[1:]:
            word = word.strip("\"'")
            if sys.platform == "win32" and WINDOWS_OPTION.match(word):
                continue
            # Also --file=../x and HEAD:.env
            for piece in {word, word.rpartition("=")[2], *re.split(r"(?<!^\w):", word)}:
                if not piece or piece.startswith("-"):
                    continue
                try:
                    path = Path(piece).expanduser()
                except RuntimeError:  # the home of an unknown user
                    return None
                paths.append(path if path.is_absolute() else cwd / path)
    return paths


def _split(command: str) -> list[str]:
    command = HARMLESS_REDIRECTS.sub("", command)
    return [part.strip() for part in COMMAND_SEPARATORS.split(command)]
