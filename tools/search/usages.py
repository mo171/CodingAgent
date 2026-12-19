"""Says who uses a function after its signature changed.

A model that changes a function can forget to look for its callers. So the result of
the edit names them, when it matters, and says nothing otherwise.

Names are compared, not types, so two methods called "run" look the same. Files that
do not import the changed file, even through another one, are listed separately.
"""

from __future__ import annotations
import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING

from tools.search.imports import ImportGraph, has_import_rules
from tools.search.outline import get_symbols
from tools.search.report import count
from utils.files import FileKind, classify, list_files

if TYPE_CHECKING:
    from codeindex.parser import Symbol

logger = logging.getLogger(__name__)

# Enough for "agent.py gets the detector from session.py", where more steps soon
# connect everything with everything. See evals/run_usages.py.
IMPORT_STEPS = 2

MAX_FILE_BYTES = 1_000_000
REPORTED_CHANGES = 3
SHOWN_FILES = 6
SHOWN_LINES = 2
LISTED_FILES = 15
MAX_LINE_LENGTH = 120

CONSTRUCTORS = {"__init__", "__new__", "constructor", "__construct", "initialize"}
_IMPORT_LINE = re.compile(r"\s*(from\s.+\simport\b|import\b|export\b.*\sfrom\s)")


@dataclass
class Change:
    symbol: Symbol
    what: str  # "signature changed" or "removed"

    @property
    def searched_name(self) -> str:
        """Nobody writes Cat.__init__(): a constructor is used through its class."""
        if self.symbol.name in CONSTRUCTORS and "." in self.symbol.qualified_name:
            return self.symbol.qualified_name.split(".")[-2]
        return self.symbol.name


@dataclass
class Usages:
    likely: dict[str, list[str]] = field(default_factory=dict)  # file -> its lines
    same_name: list[str] = field(default_factory=list)


async def describe_usages(cwd: Path, path: Path, old: str, new: str) -> str:
    """A note to add to the result of an edit, or "" if there is nothing to say."""
    try:
        return await asyncio.to_thread(_describe, Path(cwd).resolve(), path, old, new)
    except Exception:
        # The file is already saved. Nothing here may make that look like a failure.
        logger.warning(f"Cannot look for uses of {path}", exc_info=True)
        return ""


def _describe(root: Path, path: Path, old: str, new: str) -> str:
    if not path.is_relative_to(root):
        return ""
    changes = find_changes(path.name, old, new)
    if not changes:
        return ""

    project = Project(root)
    changed_file = path.relative_to(root).as_posix()
    notes = []
    for change in changes[:REPORTED_CHANGES]:
        usages = project.find_usages(change.searched_name, changed_file)
        if usages.likely or usages.same_name:
            notes.append(_show(change, usages))
    if notes and (rest := changes[REPORTED_CHANGES:]):
        names = ", ".join(change.symbol.qualified_name for change in rest[:20])
        notes.append(f"{len(rest)} more changed or removed, use grep: {names}")
    return "".join(f"\n\n{note}" for note in notes)


def find_changes(name: str, old: str, new: str) -> list[Change]:
    """Definitions that others may rely on, and that are not what they were."""
    before, after = get_symbols(name, old), get_symbols(name, new)
    if not before or after is None:
        return []

    signatures = {(s.qualified_name, _simplify(s.signature)) for s in after}
    names = {s.qualified_name for s in after}
    functions = {s.qualified_name for s in before if s.kind in {"function", "method"}}
    changes: dict[str, Change] = {}

    for symbol in before:
        owner = symbol.qualified_name.rpartition(".")[0]
        if owner in functions:
            continue  # nobody outside can use it
        if re.fullmatch(r"__\w+__", symbol.name) and symbol.name not in CONSTRUCTORS:
            continue  # used by the language, not by name
        if symbol.qualified_name not in names:
            if owner not in changes:  # a removed class includes its methods
                change = Change(symbol, "removed")
                changes.setdefault(symbol.qualified_name, change)
        elif (
            symbol.qualified_name in functions
            and (symbol.qualified_name, _simplify(symbol.signature)) not in signatures
        ):
            change = Change(symbol, "signature changed")
            changes.setdefault(symbol.qualified_name, change)
    return list(changes.values())


def _simplify(signature: str) -> str:
    """Without what a formatter changes."""
    return re.sub(r",(?=[)\]}])", "", re.sub(r"\s+", "", signature))


class Project:
    def __init__(self, root: Path):
        from codeindex.languages import is_code_file

        self.root = root
        self.files = [
            file
            for file in list_files(root)
            if is_code_file(file) and classify(file) is not FileKind.GENERATED
        ]
        self.graph = ImportGraph(self.files, self.read)
        self._texts: dict[str, str] = {}

    def read(self, file: str) -> str:
        if file not in self._texts:
            path = self.root / file
            text = ""
            try:
                # A link could lead out of the project, to a file nobody meant to share.
                if not path.is_symlink() and path.stat().st_size <= MAX_FILE_BYTES:
                    text = path.read_bytes().decode("utf-8", errors="replace")
            except OSError:
                pass
            self._texts[file] = text.replace("\r\n", "\n")
        return self._texts[file]

    def find_usages(self, name: str, changed_file: str) -> Usages:
        word = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")
        usages = Usages()

        # Tests last: what the program itself does matters more.
        for file in sorted(
            self.files,
            key=lambda file: (
                file != changed_file,
                classify(file) is FileKind.TEST,
                file,
            ),
        ):
            text = self.read(file)
            if name not in text:
                continue
            lines = text.split("\n")
            numbers = [n for n, line in enumerate(lines, 1) if word.search(line)]
            if file == changed_file:
                defined = set(_find_definitions(file, text, name, numbers))
                numbers = [number for number in numbers if number not in defined]
            if not numbers:
                continue

            if self._is_likely(file, changed_file):
                # What a file does with a name says more than that it imports it.
                calls = [n for n in numbers if not _IMPORT_LINE.match(lines[n - 1])]
                usages.likely[file] = [
                    f"  {n:>4}| {_shorten(lines[n - 1])}" for n in calls or numbers
                ]
            else:
                usages.same_name.append(file)
        return usages

    def _is_likely(self, file: str, changed_file: str) -> bool:
        if file == changed_file:
            return True
        if not has_import_rules(changed_file):
            return not has_import_rules(file)
        return self.graph.reaches(file, changed_file, IMPORT_STEPS)


def _find_definitions(
    file: str, text: str, name: str, numbers: list[int]
) -> Iterator[int]:
    """The lines that define a name. Decorators can stand above them."""
    for symbol in get_symbols(file, text) or []:
        if symbol.name == name:
            yield next((n for n in numbers if n >= symbol.start_line), 0)


def _shorten(line: str) -> str:
    line = line.strip()
    return line if len(line) <= MAX_LINE_LENGTH else line[:MAX_LINE_LENGTH] + "..."


def _show(change: Change, usages: Usages) -> str:
    title = f"{change.symbol.qualified_name}: {change.what}."
    shown = [title]

    if usages.likely:
        shown[0] += f" Used in {count(len(usages.likely), 'file')}. Check that they still fit:"
        for file, lines in list(usages.likely.items())[:SHOWN_FILES]:
            shown += [file, *lines[:SHOWN_LINES]]
            if len(lines) > SHOWN_LINES:
                shown.append(f"  (+{count(len(lines) - SHOWN_LINES, 'more line')})")
        if others := list(usages.likely)[SHOWN_FILES:]:
            shown.append(f"Also in: {_list(others)}")

    if usages.same_name:
        shown.append(
            f"Same name, but without importing this file: {_list(usages.same_name)}"
        )
    if len(usages.likely) > SHOWN_FILES or len(usages.same_name) > LISTED_FILES:
        shown.append(rf'For every line: grep "\b{change.searched_name}\b"')
    return "\n".join(shown)


def _list(files: list[str]) -> str:
    text = ", ".join(files[:LISTED_FILES])
    if len(files) > LISTED_FILES:
        text += f" and {count(len(files) - LISTED_FILES, 'more file')}"
    return text
