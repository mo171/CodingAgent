"""The only door to the files of the project.

It remembers what the model has seen, so that nothing is changed blindly, and it
notices what commands do to files.
"""

from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
from difflib import unified_diff
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
from typing import Awaitable, TypeVar
import uuid
import zipfile

from config.config import Config
from config.loader import AGENT_MD_FILES, get_data_dir
from utils.files import list_files
from utils.text import truncate_middle
from workspace.background import BackgroundCommands, News
from workspace.checks import pipes_report_failures
from workspace.command import CommandResult, run_command
from workspace.history import MISSING, FileHistory, Plan, State
from workspace.syntax import check_syntax, find_new_error

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Watching takes about 0.15 seconds for 5,000 files, before and after a command.
MAX_WATCHED_FILES = 30_000
MAX_INSTRUCTION_CHARS = 10_000
MAX_CHECKED_BYTES = 1_000_000

Snapshot = dict[str, tuple[int, int]]  # file -> time and size
SAVED = "files/"  # the folder for them in the archive of a checkpoint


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
    left_running: str | None = None  # the id in `background` of what it left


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
        self.requests: list[str] = []  # of the user, word for word
        self.broken: dict[str, str] = {}  # files that do not parse -> the error
        self.background = BackgroundCommands()
        # The files as they were known last, while something runs in the background.
        self._known: tuple[Snapshot | None, dict[str, State]] | None = None
        self._history = FileHistory(get_data_dir(config) / "undo")
        self._owns_history = True

    def open(self) -> None:
        self.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)

    async def close(self) -> None:
        await self.background.stop_all()
        # Something that still runs may hold a file there. Then the system removes it.
        shutil.rmtree(self.scratch, ignore_errors=True)
        if self._owns_history:
            self._history.close()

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

    def was_seen(self, path: Path) -> bool:
        """Has the model read it, at least in part? Also true if there is nothing to read."""
        if _key(path) in self._seen:
            return True
        try:
            return not self.read(path).content
        except (OSError, ValueError):
            return True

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

        before = self._look_before(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if not path.is_relative_to(self.scratch):
            self._history.record(path, before, self._history.look_again(path))

        # The model knows what it wrote. After an edit it knows what it knew before.
        seen = self._seen.get(_key(path))
        knew_all = like is None or not like.content or (seen and seen.complete)
        total = content.count("\n") + 1
        known = set(range(1, total + 1)) if knew_all else set()
        self._seen[_key(path)] = _Seen(_digest(data), total, known)

    def finish_change(self, path: Path, old: str | None, new: str) -> str | None:
        """Write down that a file was changed. Returns a note if that broke it."""
        name = self._name(path)
        error = find_new_error(path.name, old, new)
        if not path.is_relative_to(self.scratch):
            changes = FileChanges([name], errors={name: error} if error else {})
            changes.created = [name] if old is None else []
            self._write_down(changes)
        if error is None:
            return None
        return f"[Harness] Syntax error in {path.name}, {error}. The change is saved."

    def _name(self, path: Path) -> str:
        if path.is_relative_to(self.root):
            return path.relative_to(self.root).as_posix()
        return str(path)

    def _write_down(self, changes: FileChanges) -> None:
        files = (*changes.changed, *changes.deleted)
        if not files:
            return
        for file in files:
            self.broken.pop(file, None)
        self.broken.update(changes.errors)
        self.facts.append(Changed(files, tuple(changes.created)))
        self._get_to_know(files)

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
        if result.left:
            changes.left_running = self.background.adopt(command, result.left)
            if self._known is None:
                self._known = await asyncio.to_thread(self._look_at_all)
        return result, changes

    # ── In the background ─────────────────────────────────

    async def start(
        self, command: str, cwd: Path, env: dict[str, str]
    ) -> tuple[News, FileChanges]:
        if self._known is None:
            self._known = await asyncio.to_thread(self._look_at_all)
        pipefail = pipes_report_failures(command)
        started = await self.background.start(command, cwd, env, pipefail, len(self.facts))
        return await self.look(started.id, None, 0)

    async def look(
        self, id: str, wait_for: str | None, timeout: float
    ) -> tuple[News, FileChanges]:
        """Raises ValueError for an unknown id."""
        command = self.background.get(id)
        news = await self.background.look(command, wait_for, timeout)
        return news, await self._note_background([news])

    async def stop(self, id: str) -> tuple[News, FileChanges]:
        """Raises ValueError for an unknown id."""
        news = await self.background.stop(self.background.get(id))
        return news, await self._note_background([news])

    async def take_ended(self) -> tuple[list[News], FileChanges]:
        """Commands that ended since the last look, which the model does not know yet."""
        ended = await self.background.take_ended()
        return ended, await self._note_background(ended) if ended else FileChanges()

    async def _note_background(self, all_news: list[News]) -> FileChanges:
        changes, own = FileChanges(), 0
        if self._known is not None:
            before = len(self.facts)
            changes = await asyncio.to_thread(self._compare, *self._known)
            self._write_down(changes)
            own = len(self.facts) - before
        for news in all_news:
            command = self.background.get(news.id)
            if news.running or command.noted:
                continue
            command.noted = True
            # A check that began before a change says nothing about it.
            since = self.facts[command.first_fact : len(self.facts) - own]
            if not any(isinstance(fact, Changed) for fact in since):
                self.facts.append(Ran(news.command, news.exit_code))
        if not self.background.running:
            self._known = None
        return changes

    def _settle(self, snapshot: Snapshot | None, states: dict[str, State]) -> None:
        """Before somebody else changes files: what they are now is the work of the
        background. Otherwise nobody would know any more what they were before it."""
        if self._known is None or self._known[0] is None or snapshot is None:
            return
        old, old_states = self._known
        names = sorted(n for n in {*old, *snapshot} if old.get(n) != snapshot.get(n))
        for name in names:
            self._history.record(
                self.root / name, old_states.get(name, MISSING), states.get(name, MISSING)
            )
        self._write_down(
            FileChanges(
                changed=[name for name in names if name in snapshot],
                deleted=[name for name in names if name not in snapshot],
                created=[name for name in names if name not in old],
            )
        )
        self._known = dict(snapshot), dict(states)

    def _look_before(self, path: Path) -> State:
        """The same for a single file."""
        state = self._history.look_again(path)
        if self._known and self._known[0] is not None and path.is_relative_to(self.root):
            name = self._name(path)
            old = self._known[1].get(name, MISSING)
            # Without an entry it is new, or a file that git ignores.
            watched = name in self._known[1] or name in list_files(self.root)
            if watched and not state.is_same(old):
                self._history.record(path, old, state)
        return state

    def _get_to_know(self, files: tuple[str, ...]) -> None:
        """Whoever changed these is known. So nobody else is blamed for it later."""
        if self._known is None or self._known[0] is None:
            return
        snapshot, states = self._known
        for name in files:
            try:
                status = os.stat(self.root / name)
            except OSError:
                snapshot.pop(name, None)
                states.pop(name, None)
                continue
            snapshot[name] = (status.st_mtime_ns, status.st_size)
            states[name] = self._history.look(self.root / name)

    async def watch(self, work: Awaitable[T]) -> tuple[T, FileChanges]:
        """Do something nobody can look into, and find out what it did to the files."""
        before, states = await asyncio.to_thread(self._look_at_all)
        self._settle(before, states)
        try:
            result = await work
        except BaseException:
            # Interrupted, or it failed. What it changed until then is changed. Not in a
            # thread: nobody may wait for it any more.
            self._write_down(self._compare(before, states))
            raise
        changes = await asyncio.to_thread(self._compare, before, states)
        self._write_down(changes)
        return result, changes

    async def watch_files(self, paths: tuple[Path, ...], work: Awaitable[T]) -> T:
        """The same for a tool that says which files it writes. It may do that itself."""
        before = [self._look_before(path) for path in paths]
        try:
            return await work
        finally:
            for path, state in zip(paths, before):
                after = self._history.look_again(path)
                if not after.is_same(state) and not path.is_relative_to(self.scratch):
                    self._history.record(path, state, after)

    def _look_at_all(self) -> tuple[Snapshot | None, dict[str, State]]:
        snapshot = self._take_snapshot()
        states = {name: self._history.look(self.root / name) for name in snapshot or ()}
        return snapshot, states

    def _take_snapshot(self) -> Snapshot | None:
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

    def _compare(self, before: Snapshot | None, states: dict[str, State]) -> FileChanges:
        after = self._take_snapshot() if before is not None else None
        if before is None or after is None:
            self._history.record_unwatched()
            return FileChanges(known=False)

        changes = FileChanges(
            changed=sorted(name for name in after if before.get(name) != after[name]),
            deleted=sorted(name for name in before if name not in after),
            created=sorted(name for name in after if name not in before),
        )
        for name in (*changes.changed, *changes.deleted):
            path = self.root / name
            state = states.get(name, MISSING)
            self._history.record(path, state, self._history.look_again(path))
        small = [name for name in changes.changed if after[name][1] <= MAX_CHECKED_BYTES]
        changes.errors = self._find_errors(small[:20])
        return changes

    def _find_errors(self, names: list[str]) -> dict[str, str]:
        errors = {}
        for name in names:
            try:
                content = self.read(self.root / name).content
            except (OSError, ValueError):
                continue
            if error := check_syntax(name, content):
                errors[name] = error
        return errors

    # ── Taking back ───────────────────────────────────────

    def begin_request(self, request: str) -> None:
        """What is changed from now on is taken back together."""
        self.requests.append(request)
        if self._known is not None:
            # What happened since the last request may have been the user.
            self._known = self._look_at_all()
        if self._owns_history:
            self._history.begin(request)

    def finish_request(self) -> None:
        """What still runs may have changed something that nobody has looked at."""
        if self._known is not None:
            self._write_down(self._compare(*self._known))

    def share_history(self, child: Workspace) -> None:
        """What a sub-agent changes belongs to the request it was started for."""
        child._history = self._history
        child._owns_history = False

    def take_history(self, previous: Workspace) -> None:
        """Another conversation goes on with the same files, so undo goes on too."""
        self._history.close()
        self._history = previous._history
        previous._owns_history = False

    def plan_undo(self) -> Plan | None:
        return self._history.plan_undo()

    def put_back(self, plan: Plan) -> list[str]:
        """Carry out a plan. Returns what did not work, with the reason."""
        failed: dict[Path, str] = {}
        if plan.step is None:
            self._history.begin(plan.request)
        changes = FileChanges()
        for path, state in plan.files.items():
            before = self._history.look_again(path)
            try:
                self._put_back_file(path, state)
            except OSError as e:
                failed[path] = f"{self._name(path)}: {e}"
                continue
            if plan.step is None:
                self._history.record(path, before, self._history.look_again(path))
            gone = changes.deleted if state.digest is None else changes.changed
            gone.append(self._name(path))
        changes.errors = self._find_errors(changes.changed[:20])
        self._write_down(changes)
        self._history.finish(plan, failed)
        return list(failed.values())

    async def take_back(self, restore: bool) -> list[str]:
        """End what still runs, and undo the last request without a question: for somebody
        who only tried something out. Returns the files that stay changed."""
        await self.background.stop_all()
        self.finish_request()
        self._known = None
        plan = self._history.plan_last()
        # Changed by somebody else in between: not ours to undo.
        stay = {*plan.lost, *(plan.files if not restore else plan.changed_since)}
        for path in stay:
            plan.files.pop(path, None)
        failed = self.put_back(plan)
        return sorted(self._name(path) for path in stay) + failed

    def show_request_changes(self, max_chars: int) -> str:
        """What the current request changed, as a diff."""
        self.finish_request()
        names, parts = [], []
        for path, before, now in self._history.list_changes():
            name = self._name(path)
            what = "created" if before.digest is None else "changed"
            names.append(f"- {name} ({'deleted' if now.digest is None else what})")
            if not (before.digest is None or before.kept):
                continue
            if not (now.digest is None or now.kept):
                continue
            old, new = (self._history.get(s) if s.digest else b"" for s in (before, now))
            if b"\0" in old + new:
                continue
            lines = [
                data.decode("utf-8", errors="replace").replace("\r\n", "\n").splitlines()
                for data in (old, new)
            ]
            parts.append("\n".join(unified_diff(*lines, name, name, lineterm="")))
        return truncate_middle("\n\n".join(["\n".join(names), *parts]), max_chars)

    def _put_back_file(self, path: Path, state: State) -> None:
        if state.digest is None:
            path.unlink(missing_ok=True)
            return
        existed = path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self._history.get(state))
        if state.mode is not None and not existed:
            os.chmod(path, state.mode)

    def save_files(self, file: Path) -> None:
        """All files of the project, for a checkpoint. All or nothing."""
        try:
            self._save_files(file)
        except BaseException:
            file.unlink(missing_ok=True)
            raise

    def _save_files(self, file: Path) -> None:
        left_out = []
        with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for name in list_files(self.root):
                path = self.root / name
                state = self._history.look(path)
                if state.digest is None:
                    continue  # deleted, but git still knows it
                if not state.kept:
                    left_out.append(name)
                    continue
                entry = zipfile.ZipInfo(SAVED + name)
                entry.external_attr = (state.mode or 0) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, self._history.get(state))
            about = {"root": str(self.root), "left_out": left_out}
            archive.writestr("about.json", json.dumps(about))

    def plan_restore(self, file: Path) -> Plan | None:
        """What to change so that the files are as in save_files(). None if they are."""
        states = {}
        with zipfile.ZipFile(file) as archive:
            about = json.loads(archive.read("about.json"))
            if about["root"] != str(self.root):
                raise ValueError(f"The files are those of another project: {about['root']}")
            for entry in archive.infolist():
                if not entry.filename.startswith(SAVED):
                    continue
                path = self.root / entry.filename.removeprefix(SAVED)
                mode = (entry.external_attr >> 16) or None
                states[path] = self._history.keep(archive.read(entry), mode)
        left_out = {self.root / name for name in about["left_out"]}
        for name in list_files(self.root):
            path = self.root / name
            if path not in left_out:
                states.setdefault(path, MISSING)
        return self._history.plan_states("/restore", states)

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
