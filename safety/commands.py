"""What can be said about a shell command from its text.

These lists save questions. They are not a wall: `python -c "..."` can do anything, so
whatever is not known to be harmless needs a question. Only a container is a wall.
"""

from __future__ import annotations
import glob
import os
from pathlib import Path
import re
import shlex

from utils.paths import to_native
from workspace.command import get_shell

# Where a command name can begin: the start, after a separator, or after sudo.
# An optional folder covers forms such as /sbin/shutdown.
COMMAND_START = r"(?:^|[;&|(`]|\bsudo\s|\bcmd(?:\.exe)?\s+//?c\s+[\"']?)\s*(?:\S*/)?"
# A whole drive, or everything of a user, for the Windows commands.
WINDOWS_ROOT = r"[\"']?([a-z]:[\\/]?(\*\S*)?|[\\/]|%(userprofile|systemroot|systemdrive)%[\\/]?)[\"']?(\s|$)"

# The same as bash writes it, where /c is a drive as well.
BASH_ROOT = (
    r"(/([a-z]/?)?|[a-z]:[\\/]*|~/?|\$\{?(HOME|USERPROFILE|SYSTEMROOT|SYSTEMDRIVE)\}?[\\/]?)"
    r"\*?[\"']?(\s|$)"
)

RECURSIVE_RM = r"(?<![\w-])rm\b(?=[^;&|]*\s(-[a-z]*r[a-z]*|--recursive)\b)[^;&|]*\s[\"']?"

# These can destroy the system. No mode allows them.
FORBIDDEN_PATTERNS = [
    RECURSIVE_RM + BASH_ROOT,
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
    RECURSIVE_RM + r"([~*]|/(?!tmp/\w(?!\S*\.\.))|\$HOME)",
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
    r"^(ls|dir|pwd|cd|echo|cat|type|head|tail|wc)(\s|$)",
    r"^(less|more)(\s+[^-+\s]\S*)*\s*$",
    r"^(find|locate|which|where|whereis|stat)(\s|$)",
    r"^file(?!.*\s(-\w*c|--c))(\s|$)",
    # Development tools (read-only)
    r"^git\s+(status|log|diff|show)(\s|$)",
    r"^git\s+(branch|remote|tag)(\s+(-v|-vv|-a|-r|-l|--list|--all|--verbose))*\s*$",
    r"^(npm|yarn|pnpm)\s+(list|ls|outdated)(\s|$)",
    r"^pip\s+(list|show|freeze)(\s|$)",
    r"^cargo\s+(tree|search)(\s|$)",
    # Text processing (usually safe)
    r"^(grep|findstr|cut|tr|diff|comm)(\s|$)",
    r"^sort(?!.*\s(-\w*o|/o|--o|--co))(\s|$)",
    r"^uniq(\s+-\S+)*\s*$",
    r"^sed\s+-n\s+[\"']?\d+(,\d+)?p[\"']?(\s+[^-\s]\S*)*\s*$",
    # System info
    r"^date(?!.*\s(-\w*s|--s))(\s|$)",
    r"^(cal|uptime|whoami|id|groups|hostname|uname)(\s|$)",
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
    r"\s(-delete|-exec|-execdir|-ok|-okdir|-fprint\w*|-fls|--ou\w*)\b",
    re.IGNORECASE,
)

# What stands for something else: a variable, a text with codes, a list in braces.
BASH_VARIABLE = re.compile(r"\$[\w{(\[@*#?$!'-]")
BASH_LIST = re.compile(r"\{[^{}\s]*(,|\.\.)[^{}\s]*\}")
CMD_VARIABLE = re.compile(r"\$\{?\w|%[A-Za-z_]\w+%")
CMD_OPTION = re.compile(r"^/[A-Za-z?]{1,2}(:.*)?$")
QUOTED = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.""", re.DOTALL)
GLOB = re.compile(r"[*?\[]")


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


def find_paths(command: str, cwd: Path, posix: bool | None = None) -> list[Path] | None:
    """The files and folders a safe command names. None if that cannot be told. Without
    `posix`, for the shell that will run it."""
    if posix is None:
        posix = get_shell().posix
    paths: list[Path] = []
    folders = [cwd]  # where it may be by then
    parts = re.split(f"({COMMAND_SEPARATORS.pattern})", HARMLESS_REDIRECTS.sub("", command))
    for part, separator in zip(parts[::2], [*parts[1::2], ""]):
        words = _read_words(part, posix)
        if words is None:
            return None
        found = [_to_paths(word, folder) for word in words[1:] for folder in folders]
        if None in found:
            return None
        paths += [path for some in found for path in some]

        if words and words[0].lower() == "cd":
            goals = [word for word in words[1:] if not word.startswith("-")]
            if posix and len(goals) != 1:
                return None  # home, or where it was before
            gone = [Path(os.path.normpath(f / to_native(g))) for g in goals for f in folders]
            # Only after "&&" is it sure that it went there.
            folders = (gone or folders) if separator == "&&" else [*folders, *gone]
    return paths


def _read_words(part: str, posix: bool) -> list[str] | None:
    """The words as the program gets them, or None if only the shell knows them."""
    if not posix:
        if CMD_VARIABLE.search(part):
            return None
        try:
            words = shlex.split(part, posix=False)
        except ValueError:
            return None
        words = [word.strip("\"'") for word in words]
        return [w for i, w in enumerate(words) if i == 0 or not CMD_OPTION.match(w)]

    def without(quotes: str) -> str:
        return QUOTED.sub(lambda m: "Q" if m[0][0] in quotes else m[0], part)

    bare = without("'\"\\")
    if BASH_VARIABLE.search(without("'\\")) or BASH_LIST.search(bare) or "$Q" in bare:
        return None
    try:
        words = shlex.split(part)
    except ValueError:
        return None
    # "C:x" is C:/x there, and not x in the present folder of that drive.
    return [re.sub(r"^([A-Za-z]:)(?![\\/])", r"\1/", word) for word in words]


def _to_paths(word: str, folder: Path) -> list[Path] | None:
    """Everything in a word that may be a path."""
    # Also --file=../x, -f../x and HEAD:.env
    pieces = {word, word.rpartition("=")[2], *re.split(r"(?<!^\w):", word)}
    if re.match(r"-[^-]", word):
        pieces.add(word[2:])
    paths = []
    for piece in pieces:
        if not piece or piece.startswith("-"):
            continue
        try:
            path = folder / Path(to_native(piece)).expanduser()
        except RuntimeError:  # the home of an unknown user
            return None
        paths.append(path)
        if GLOB.search(piece):
            paths += [Path(found) for found in glob.glob(str(path))]
    return paths


def _split(command: str) -> list[str]:
    command = HARMLESS_REDIRECTS.sub("", command)
    return [part.strip() for part in COMMAND_SEPARATORS.split(command)]
