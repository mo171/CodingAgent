"""What the files were before each request, so that it can be taken back.

It keeps plain copies and does not use git: git stores only a reference for a repository
inside another one, may change line ends, and is not installed everywhere.
"""

from __future__ import annotations
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path
import stat
import tempfile
import threading
from typing import BinaryIO, Iterable

logger = logging.getLogger(__name__)

# Larger files, and everything after so many bytes in one session, are not kept.
MAX_FILE_BYTES = 5_000_000
MAX_BYTES = 500_000_000


@dataclass(frozen=True)
class State:
    """One file at one time."""

    digest: str | None  # None if there was no file
    kept: bool = True  # False if only the digest is known, or not even that
    mode: int | None = field(default=None, compare=False)

    def is_same(self, other: State) -> bool:
        return self.digest == other.digest and self.digest != ""


MISSING = State(None)
UNREADABLE = State("", kept=False)


@dataclass
class _Step:
    """What one request did."""

    request: str
    before: dict[Path, State] = field(default_factory=dict)
    after: dict[Path, State] = field(default_factory=dict)
    touched: set[Path] = field(default_factory=set)  # by somebody else in between
    unwatched: bool = False  # a command ran that nobody could watch


@dataclass
class Plan:
    """What would be brought back. Nothing is done yet."""

    request: str
    files: dict[Path, State]
    changed_since: list[Path] = field(default_factory=list)  # by the user, or by a program
    lost: list[Path] = field(default_factory=list)  # changed, but no copy
    unwatched: bool = False
    step: int | None = None  # None: not an undo, so it becomes a step of its own


class FileHistory:
    def __init__(self, folder: Path):
        self._folder = folder
        # All copies one after the other. It has no name that others could use, and the
        # system removes it, also after a crash. One file for each copy is 10 times slower.
        self._copies: BinaryIO | None = None
        self._size = 0
        self._places: dict[str, tuple[int, int]] = {}  # digest -> start, length
        # So that a file that did not change is not read again.
        self._known: dict[Path, tuple[tuple[int, int], State]] = {}
        self._steps: list[_Step] = []
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            if self._copies is not None:
                self._copies.close()
                self._copies = None
            self._size = 0
            self._places.clear()
            self._known.clear()
            self._steps.clear()

    def begin(self, request: str) -> None:
        self._steps.append(_Step(request))

    # ── Keeping ───────────────────────────────────────────

    def look(self, path: Path) -> State:
        """The state of a file now, with a copy if there is room."""
        try:
            status = os.stat(path)
            if not stat.S_ISREG(status.st_mode):
                return UNREADABLE
            stamp = (status.st_mtime_ns, status.st_size)
            known = self._known.get(path)
            if known and known[0] == stamp:
                return known[1]
            state = self._read(path, status.st_size, stat.S_IMODE(status.st_mode))
        except FileNotFoundError:
            return MISSING
        except OSError as e:
            logger.warning(f"No copy of {path}: {e}")
            return UNREADABLE
        self._known[path] = (stamp, state)
        return state

    def look_again(self, path: Path) -> State:
        """Without trust in time and size: a change right after a look may not show."""
        self._known.pop(path, None)
        return self.look(path)

    def _read(self, path: Path, size: int, mode: int) -> State:
        if size > MAX_FILE_BYTES:
            with path.open("rb") as file:
                digest = hashlib.sha256()
                while part := file.read(1_000_000):
                    digest.update(part)
            return State(digest.hexdigest(), False, mode)
        data = path.read_bytes()
        return self.keep(data, mode)

    def keep(self, data: bytes, mode: int | None = None) -> State:
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            if digest in self._places:
                return State(digest, True, mode)
            if len(data) > MAX_FILE_BYTES or self._size + len(data) > MAX_BYTES:
                return State(digest, False, mode)
            if self._copies is None:
                self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._copies = tempfile.TemporaryFile(dir=self._folder)
            self._copies.seek(self._size)
            self._copies.write(data)
            self._places[digest] = (self._size, len(data))
            self._size += len(data)
        return State(digest, True, mode)

    def get(self, state: State) -> bytes:
        with self._lock:
            start, length = self._places[state.digest]
            self._copies.seek(start)
            return self._copies.read(length)

    # ── Writing down ──────────────────────────────────────

    def record(self, path: Path, before: State, after: State) -> None:
        """The agent changed this file."""
        step = self._current()
        if path in step.after and after.is_same(step.after[path]):
            return  # known already
        if path in step.after and not before.is_same(step.after[path]):
            step.touched.add(path)
        step.before.setdefault(path, before)
        step.after[path] = after

    def record_unwatched(self) -> None:
        self._current().unwatched = True

    def _current(self) -> _Step:
        if not self._steps:
            self.begin("")
        return self._steps[-1]

    # ── Taking back ───────────────────────────────────────

    def plan_undo(self) -> Plan | None:
        """The last request that changed something which is still changed."""
        for number in range(len(self._steps) - 1, -1, -1):
            plan = self._plan_step(number)
            if plan.files or plan.lost:
                return plan
        return None

    def _plan_step(self, number: int) -> Plan:
        step = self._steps[number]
        plan = Plan(step.request, {}, unwatched=step.unwatched, step=number)
        for path, before in step.before.items():
            now = self.look_again(path)
            if now.is_same(before):
                continue
            if not before.kept:
                plan.lost.append(path)
                continue
            plan.files[path] = before
            if path in step.touched or not now.is_same(step.after[path]):
                plan.changed_since.append(path)
        return plan

    def plan_last(self) -> Plan:
        """Only the last request, even if it changed nothing."""
        self._current()
        return self._plan_step(len(self._steps) - 1)

    def list_changes(self) -> list[tuple[Path, State, State]]:
        """What is different since the last request began: file, before, now."""
        changes = [(p, s, self.look_again(p)) for p, s in self._current().before.items()]
        return [change for change in changes if not change[1].is_same(change[2])]

    def plan_states(self, request: str, states: dict[Path, State]) -> Plan | None:
        """Bring files to these states. What has no copy now is left alone."""
        plan = Plan(request, {})
        for path, wanted in states.items():
            now = self.look_again(path)
            if now.is_same(wanted):
                continue
            if wanted.kept and now.kept:
                plan.files[path] = wanted
            else:
                plan.lost.append(path)
        return plan if plan.files or plan.lost else None

    def finish(self, plan: Plan, failed: Iterable[Path]) -> None:
        """The plan was carried out, except for these files."""
        if plan.step is None:
            return
        step = self._steps[plan.step]
        del self._steps[plan.step :]
        left = set(failed)
        if left:
            step.before = {p: s for p, s in step.before.items() if p in left}
            self._steps.append(step)
