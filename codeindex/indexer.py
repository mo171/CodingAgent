"""Keeps the index equal to the files on disk."""

from collections.abc import Callable
from functools import lru_cache
import hashlib
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
from typing import TypeVar

from codeindex.languages import is_code_file
from codeindex.parser import ParsedFile, Symbol, parse_code
from codeindex.search import SearchResult, search
from codeindex.store import Store, add_file, read_symbols, remove_file, transaction
from config.config import Config
from config.loader import get_data_dir
from utils.paths import IGNORED_DIRECTORIES

logger = logging.getLogger(__name__)

MAX_FILES = 20_000
MAX_FILE_BYTES = 1_000_000
# Longer lines on average mean generated code, such as a bundle.
MAX_AVERAGE_LINE = 300
# Saved after every batch, so that an interrupted first run is not lost.
BATCH_SIZE = 200

Result = TypeVar("Result")


class CodeIndex:
    def __init__(self, root: Path, database: Path):
        self.root = root
        self.database = database
        self._store = Store(database)
        self._lock = threading.Lock()

    def search(self, query: str, path: str = ".", limit: int = 8) -> list[SearchResult]:
        return self._use(lambda connection: search(connection, query, path, limit))

    def list_symbols(self, path: str = ".") -> dict[str, list[Symbol]]:
        """Every code file below a folder, with its symbols."""
        return self._use(lambda connection: read_symbols(connection, path))

    def refresh(self) -> None:
        self._use(lambda connection: None)

    def _use(self, action: Callable[[sqlite3.Connection], Result]) -> Result:
        """Bring the index up to date, then read from it."""
        with self._lock:
            try:
                return self._refresh_and_run(action)
            except sqlite3.OperationalError:
                raise  # for example locked: the file itself may be fine
            except sqlite3.DatabaseError as e:
                logger.warning(f"Building a damaged code index again: {e}")
                self._store.delete()
                return self._refresh_and_run(action)

    def _refresh_and_run(self, action: Callable[[sqlite3.Connection], Result]) -> Result:
        with self._store.connect() as connection:
            self._refresh(connection)
            return action(connection)

    def _refresh(self, connection: sqlite3.Connection) -> None:
        known = {
            path: (mtime_ns, size, file_hash)
            for path, mtime_ns, size, file_hash in connection.execute(
                "SELECT path, mtime_ns, size, hash FROM files"
            )
        }
        current: dict[str, os.stat_result] = {}
        for path in self._list_files():
            file = self.root / path
            try:
                # A link could lead out of the project, to a file nobody meant to share.
                if not file.is_symlink() and file.is_file():
                    current[path] = file.stat()
            except OSError:
                continue

        deleted = [path for path in known if path not in current]
        changed = [
            path
            for path, stat in current.items()
            if path not in known or known[path][:2] != (stat.st_mtime_ns, stat.st_size)
        ]

        for start in range(0, len(deleted), BATCH_SIZE):
            with transaction(connection):
                for path in deleted[start : start + BATCH_SIZE]:
                    remove_file(connection, path)

        for start in range(0, len(changed), BATCH_SIZE):
            batch = changed[start : start + BATCH_SIZE]
            updates = []
            for path in batch:
                old_hash = known[path][2] if path in known else None
                update = self._read_file(path, current[path], old_hash)
                if update is not None:
                    updates.append(update)

            # Parsing is slow, so it is done before others are locked out.
            with transaction(connection):
                for path, stat, file_hash, parsed in updates:
                    if parsed is None:
                        connection.execute(
                            "UPDATE files SET mtime_ns = ?, size = ? WHERE path = ?",
                            (stat.st_mtime_ns, stat.st_size, path),
                        )
                    else:
                        add_file(
                            connection,
                            path,
                            stat.st_mtime_ns,
                            stat.st_size,
                            file_hash,
                            parsed,
                        )

    def _read_file(
        self, path: str, stat: os.stat_result, old_hash: bytes | None
    ) -> tuple[str, os.stat_result, bytes, ParsedFile | None] | None:
        """What to store for a file. None instead of a ParsedFile: nothing changed."""
        if stat.st_size > MAX_FILE_BYTES:
            return path, stat, b"", ParsedFile()

        try:
            source = (self.root / path).read_bytes()
        except OSError:
            return None  # gone or locked: the next refresh tries again

        file_hash = hashlib.blake2b(source, digest_size=16).digest()
        if file_hash == old_hash:
            return path, stat, file_hash, None

        is_generated = len(source) / (source.count(b"\n") + 1) > MAX_AVERAGE_LINE
        if b"\0" in source[:8192] or is_generated:
            return path, stat, file_hash, ParsedFile()

        return path, stat, file_hash, parse_code(path, source)

    def _list_files(self) -> list[str]:
        files = [path for path in self._list_all_files() if is_code_file(path)]
        if len(files) > MAX_FILES:
            logger.warning(
                f"Only {MAX_FILES} of {len(files)} code files in {self.root} are indexed"
            )
        return sorted(files)[:MAX_FILES]

    def _list_all_files(self) -> list[str]:
        # An empty answer also means: this whole folder is ignored by a repository
        # around it. The user chose to work here, so look at it anyway.
        return self._ask_git() or self._walk()

    def _ask_git(self) -> list[str]:
        git = shutil.which("git")
        if git is None:
            return []
        try:
            listed = subprocess.run(
                # A project may name a program as its "fsmonitor". Do not run it.
                [git, "-c", "core.fsmonitor=false", "ls-files"]
                + ["--cached", "--others", "--exclude-standard", "-z"],
                cwd=self.root,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if listed.returncode != 0:  # not a repository
            return []
        names = listed.stdout.decode("utf-8", errors="replace").split("\0")
        # A file with a merge conflict is listed several times.
        return list(dict.fromkeys(name for name in names if name))

    def _walk(self) -> list[str]:
        found = []
        for folder, folders, names in os.walk(self.root):
            folders[:] = [
                name
                for name in folders
                if name not in IGNORED_DIRECTORIES and not name.startswith(".")
            ]
            relative = Path(folder).relative_to(self.root)
            found += [(relative / name).as_posix() for name in names]
        return found


@lru_cache(maxsize=None)
def _open_index(root: Path, data_dir: Path) -> CodeIndex:
    name = hashlib.blake2b(str(root).encode("utf-8"), digest_size=8).hexdigest()
    return CodeIndex(root, data_dir / "index" / f"{name}.db")


def get_code_index(config: Config) -> CodeIndex:
    """The index of the working directory. Sub-agents share the one of their parent."""
    return _open_index(config.cwd.resolve(), get_data_dir(config))
