"""The only door to the files of the project.

It remembers what the model has seen, so that nothing is changed blindly, and it
notices what commands do to files.
"""

from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path
import shutil
import tempfile
from typing import Awaitable, TypeVar
import uuid

from config.config import Config
from config.loader import AGENT_MD_FILES
from utils.files import list_files
from utils.text import truncate_middle
from workspace.checks import pipes_report_failures
from workspace.command import CommandResult, run_command
from workspace.syntax import check_syntax, find_new_error

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Watching takes about 0.15 seconds for 5,000 files, before and after a command.
MAX_WATCHED_FILES = 30_000
MAX_INSTRUCTION_CHARS = 10_000
MAX_CHECKED_BYTES = 1_000_000


class Unseen(Exception):
    """The model wants to change a file whose present content it does not know."""


@dataclass
class Text:
    """The content of a file, and how to write it back the same way."""

    content: str  # lines end with "\n"
    encoding: str
    newline: str
    digest: str


@dataclass
class _Seen:
    digest: str
    total: int = 0  # lines of the file
    lines: set[int] = field(default_factory=set)

    @property
    def complete(self) -> bool:
        return len(self.lines) >= self.total


@dataclass
class FileChanges:
    """What a command did to the files. `known` is False if nobody could watch."""

    changed: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)  # also in `changed`
    errors: dict[str, str] = field(default_factory=dict)  # file -> syntax error
    known: bool = True


@dataclass(frozen=True)
class Changed:
    """Files were changed, by a tool or by a command."""

    files: tuple[str, ...]
    created: tuple[str, ...] = ()  # those that were not there before


@dataclass(frozen=True)
class Ran:
    """A command came to an end."""

    command: str
    exit_code: int | None  # None if it was stopped


class Workspace:
    def __init__(self, config: Config):
        self.root = Path(config.cwd).resolve()
        # For attempts of the model. Not a part of the project, and gone at the end.
        name = f"ai-agent-{uuid.uuid4().hex[:8]}"
        self.scratch = Path(tempfile.gettempdir()).resolve() / name
        self._seen: dict[str, _Seen] = {}
        self._instructions_shown: set[Path] = set()
        # What really happened, in this order. Only added to.
        self.facts: list[Changed | Ran] = []
        self.broken: dict[str, str] = {}  # files that do not parse -> the error

    def open(self) -> None:
        self.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)

    def close(self) -> None:
        # Something that still runs may hold a file there. Then the system removes it.
        shutil.rmtree(self.scratch, ignore_errors=True)

    # ── Reading ───────────────────────────────────────────

    def read(self, path: Path) -> Text:
        """Raises OSError, or ValueError for a file that is not text."""
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            raise ValueError(f"{path.name} is a binary file")
        if data.startswith(b"\xef\xbb\xbf"):
            encoding = "utf-8-sig"
        else:
            encoding = "utf-8"
        try:
            content = data.decode(encoding)
        except UnicodeDecodeError:
            # Every byte has a character here, so it can be written back unchanged.
            encoding = "latin-1"
            content = data.decode(encoding)

        # What most lines use, so that an edit can keep it.
        windows = data.count(b"\r\n") * 2 > data.count(b"\n")
        content = content.replace("\r\n", "\n").replace("\r", "\n")
        return Text(content, encoding, "\r\n" if windows else "\n", _digest(data))

    def mark_seen(self, path: Path, text: Text, first: int, last: int) -> None:
        """The model was shown these lines."""
        seen = self._seen.get(_key(path))
        if seen is None or seen.digest != text.digest:
            seen = self._seen[_key(path)] = _Seen(text.digest)
        seen.total = text.content.removesuffix("\n").count("\n") + 1 if text.content else 0
        seen.lines.update(range(first, last + 1))

    def require_seen(self, path: Path, text: Text, complete: bool = False) -> None:
        """Raises Unseen unless the model knows this content."""
        seen = self._seen.get(_key(path))
        if not text.content:
            return
        if seen is None:
            raise Unseen(f"Read {path} first. It was not changed.")
        if seen.digest != text.digest:
            raise Unseen(
                f"{path} has changed since you read it, by the user or by a command. "
                "Read it again. It was not changed now."
            )
        if complete and not seen.complete:
            raise Unseen(
                f"You have seen only a part of {path}, and this would replace all of "
                "it. Read the rest first, or use edit. It was not changed."
            )

    # ── Writing ───────────────────────────────────────────

    def write(self, path: Path, content: str, like: Text | None = None) -> None:
        """Write text, exactly as given or in the way of the file it replaces."""
        encoding = "utf-8"
        if like is not None:
            encoding = like.encoding
            content = content.replace("\r\n", "\n").replace("\n", like.newline)
        try:
            data = content.encode(encoding)
        except UnicodeEncodeError as e:
            raise ValueError(
                f"{path.name} is not UTF-8 but {encoding}, which has no {e.object[e.start]!r}"
            ) from e

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

        # The model knows what it wrote. After an edit it knows what it knew before.
        before = self._seen.get(_key(path))
        knew_all = like is None or not like.content or (before and before.complete)
        total = content.count("\n") + 1
        known = set(range(1, total + 1)) if knew_all else set()
        self._seen[_key(path)] = _Seen(_digest(data), total, known)

    def finish_change(self, path: Path, old: str | None, new: str) -> str | None:
        """Write down that a file was changed. Returns a note if that broke it."""
        name = str(path)
        if path.is_relative_to(self.root):
            name = path.relative_to(self.root).as_posix()
        error = find_new_error(path.name, old, new)
        if not path.is_relative_to(self.scratch):
            changes = FileChanges([name], errors={name: error} if error else {})
            changes.created = [name] if old is None else []
            self._write_down(changes)
        if error is None:
            return None
        return f"[Harness] Syntax error in {path.name}, {error}. The change is saved."

    def _write_down(self, changes: FileChanges) -> None:
        files = (*changes.changed, *changes.deleted)
        if not files:
            return
        for file in files:
            self.broken.pop(file, None)
        self.broken.update(changes.errors)
        self.facts.append(Changed(files, tuple(changes.created)))

    def adopt(self, other: Workspace) -> None:
        """Take over what a sub-agent did in a workspace of its own."""
        self.facts += other.facts
        self.broken.update(other.broken)

    # ── Commands ──────────────────────────────────────────

    async def run(
        self, command: str, cwd: Path, env: dict[str, str], timeout: float
    ) -> tuple[CommandResult, FileChanges]:
        pipefail = pipes_report_failures(command)
        work = run_command(command, cwd, env, timeout, pipefail)
        result, changes = await self.watch(work)
        # What a check itself writes, such as a report, does not make it outdated. So
        # the command comes after its changes.
        self.facts.append(Ran(command, result.exit_code))
        return result, changes

    async def watch(self, work: Awaitable[T]) -> tuple[T, FileChanges]:
        """Do something nobody can look into, and find out what it did to the files."""
        before = await asyncio.to_thread(self._take_snapshot)
        result = await work
        changes = await asyncio.to_thread(self._compare, before)
        self._write_down(changes)
        return result, changes

    def _take_snapshot(self) -> dict[str, tuple[int, int]] | None:
        """Time and size of every file of the project. Not those that git ignores."""
        names = list_files(self.root)
        if len(names) > MAX_WATCHED_FILES:
            logger.info(f"{len(names)} files are too many to watch")
            return None
        snapshot = {}
        for name in names:
            try:
                status = os.stat(self.root / name)
            except OSError:
                continue  # deleted, but git still knows it
            snapshot[name] = (status.st_mtime_ns, status.st_size)
        return snapshot

    def _compare(self, before: dict[str, tuple[int, int]] | None) -> FileChanges:
        after = self._take_snapshot() if before is not None else None
        if before is None or after is None:
            return FileChanges(known=False)

        changes = FileChanges(
            changed=sorted(name for name in after if before.get(name) != after[name]),
            deleted=sorted(name for name in before if name not in after),
            created=sorted(name for name in after if name not in before),
        )
        for name in changes.changed[:20]:
            if after[name][1] > MAX_CHECKED_BYTES:
                continue
            try:
                content = self.read(self.root / name).content
            except (OSError, ValueError):
                continue
            if error := check_syntax(name, content):
                changes.errors[name] = error
        return changes

    # ── Instructions ──────────────────────────────────────

    def get_new_instructions(self, path: Path) -> list[str]:
        """AGENTS.md of the folders that lead to `path`, each only once. The one of the
        project itself is part of the system prompt."""
        if not path.is_relative_to(self.root):
            return []
        folder = path if path.is_dir() else path.parent
        folders = [folder, *folder.parents]
        folders = folders[: folders.index(self.root)] if self.root in folders else []

        found = []
        for folder in reversed(folders):
            files = (folder / name for name in AGENT_MD_FILES)
            file = next((file for file in files if file.is_file()), None)
            if file is None or file in self._instructions_shown:
                continue
            self._instructions_shown.add(file)
            if file == path:
                continue  # the model is reading it right now
            try:
                text = self.read(file).content
            except (OSError, ValueError) as e:
                text = f"(It cannot be read: {e})"
            below = folder.relative_to(self.root).as_posix()
            found.append(
                f"[Harness] Instructions for everything below {below}/ ({file.name}):\n"
                + truncate_middle(text, MAX_INSTRUCTION_CHARS)
            )
        return found

    def forget_instructions(self) -> None:
        """They are no longer in front of the model, so show them again when needed."""
        self._instructions_shown.clear()


def _key(path: Path) -> str:
    return os.path.normcase(path.resolve())


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
