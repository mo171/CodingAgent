"""Which files belong to a project, and what kind of file each one is."""

from enum import Enum
import os
from pathlib import Path
import re
import shutil
import subprocess

from utils.paths import IGNORED_DIRECTORIES

GIT_TIMEOUT_SEC = 60
# Hidden folders are mostly caches. These hold things people write.
USEFUL_HIDDEN_FOLDERS = {".github", ".ai-agent"}


def list_files(root: Path) -> list[str]:
    """Every file of a project, as "folder/name" below `root`.

    Git knows best what belongs to a project. Where there is no repository, all
    files count, except those in folders for caches and installed packages.
    """
    # Nothing listed also means: a repository around this folder ignores it. The
    # user chose to work here, so look at it anyway.
    return _ask_git(root) or _walk(root)


def _ask_git(root: Path) -> list[str]:
    git = shutil.which("git")
    if git is None:
        return []
    try:
        listed = subprocess.run(
            # A project may name a program as its "fsmonitor". Do not run it.
            [git, "-c", "core.fsmonitor=false", "ls-files"]
            + ["--cached", "--others", "--exclude-standard", "-z"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_TIMEOUT_SEC,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if listed.returncode != 0:  # not a repository
        return []

    # A file with a merge conflict is listed several times.
    names = dict.fromkeys(listed.stdout.decode("utf-8", errors="replace").split("\0"))
    names.pop("", None)
    has_submodules = (root / ".gitmodules").exists()

    files = []
    for name in names:
        # Git shows a repository inside this one as a single name.
        if name.endswith("/") or (has_submodules and (root / name).is_dir()):
            folder = name.rstrip("/")
            # A submodule that was never downloaded is an empty folder. Git would
            # answer for the repository around it, and this would never end.
            if (root / folder / ".git").exists():
                files += [f"{folder}/{inner}" for inner in list_files(root / folder)]
        else:
            files.append(name)
    return files


def _walk(root: Path) -> list[str]:
    files = []
    for folder, folders, names in os.walk(root):
        relative = Path(folder).relative_to(root)
        kept = []
        for name in folders:
            if name in IGNORED_DIRECTORIES:
                continue
            if name.startswith(".") and name not in USEFUL_HIDDEN_FOLDERS:
                continue
            if (Path(folder) / name / ".git").exists():
                inner_files = _ask_git(Path(folder) / name)
                if inner_files:
                    prefix = (relative / name).as_posix()
                    files += [f"{prefix}/{inner}" for inner in inner_files]
                    continue
            kept.append(name)
        folders[:] = kept
        files += [(relative / name).as_posix() for name in names]
    return files


class FileKind(str, Enum):
    CODE = "code"  # also everything unknown
    TEST = "test"
    DOCS = "docs"
    CONFIG = "config"
    DATA = "data"
    GENERATED = "generated"
    SECRET = "secret"


def _pattern(*alternatives: str) -> re.Pattern[str]:
    return re.compile("|".join(alternatives), re.IGNORECASE)


# The first that fits decides.
_KINDS = [
    (
        FileKind.CONFIG,
        _pattern(r"(^|[/.])env\.(example|sample|template|dist)$"),
    ),
    (
        FileKind.SECRET,
        _pattern(
            r"(^|/)\.env(\.[^/]*)?$",
            r"\.(env|pem|key|p12|pfx|keystore)$",
            r"(^|/)(id_(rsa|dsa|ecdsa|ed25519)|\.npmrc|\.pypirc|\.netrc|credentials)$",
            r"(^|/)\.ai-agent/config\.toml$",
        ),
    ),
    (
        FileKind.GENERATED,
        _pattern(
            r"\.map$",
            r"[.-]min\.(js|css)$",
            r"(^|/)(dist|node_modules|site-packages|__pycache__|\.next|\.nuxt)/",
        ),
    ),
    (
        FileKind.DATA,
        _pattern(
            r"\.(csv|tsv|ipynb|svg|lock|log|parquet|geojson)$",
            r"(^|/)(package-lock\.json|pnpm-lock\.yaml|go\.sum)$",
        ),
    ),
    (
        FileKind.TEST,
        _pattern(
            r"(^|/)(tests?|__tests__|spec)/",
            r"(^|/)(test_|conftest\.)",
            r"[._-](test|spec)s?\.\w+$",
        ),
    ),
    (
        FileKind.DOCS,
        _pattern(
            r"\.(md|mdx|rst|adoc|txt)$", r"(^|/)(licen[sc]e|changelog|authors|notice)$"
        ),
    ),
    (
        FileKind.CONFIG,
        _pattern(
            r"\.(ya?ml|json|jsonc|toml|ini|cfg|conf|cnf|xml|properties)$",
            r"(^|/)\.[^/]+$",
        ),
    ),
]


def classify(path: str) -> FileKind:
    """The kind of a file, judged by its path alone."""
    for kind, pattern in _KINDS:
        if pattern.search(path):
            return kind
    return FileKind.CODE


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """A glob for "folder/name" paths. Without a "/", it fits a name in any folder."""
    pattern = pattern.replace("\\", "/").removeprefix("./")
    if "/" not in pattern:
        pattern = f"**/{pattern}"

    regex = ""
    position = 0
    open_braces = 0
    while position < len(pattern):
        character = pattern[position]
        closing = pattern.find("]", position + 2)
        if pattern.startswith("**/", position):
            regex += "(?:.*/)?"
            position += 3
            continue
        if pattern.startswith("**", position):
            regex += ".*"
            position += 2
            continue
        if character == "*":
            regex += "[^/]*"
        elif character == "?":
            regex += "[^/]"
        elif character == "[" and closing > 0:
            inside = pattern[position + 1 : closing].replace("\\", r"\\")
            if inside.startswith("!"):
                inside = "^" + inside[1:]
            regex += f"[{inside}]"
            position = closing
        elif character == "{" and "}" in pattern[position:]:
            regex += "(?:"
            open_braces += 1
        elif character == "}" and open_braces:
            regex += ")"
            open_braces -= 1
        elif character == "," and open_braces:
            regex += "|"
        else:
            regex += re.escape(character)
        position += 1

    return re.compile(regex)
