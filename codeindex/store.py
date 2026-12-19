"""The database file: one row for each file, symbol and searchable piece of code."""

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3

from codeindex.parser import ParsedFile, Symbol
from codeindex.text import split_name, split_names_in_code

# Raise this when the tables or the parser change. Old files are then built again.
SCHEMA_VERSION = 1

# A second agent may be writing. Wait for it instead of giving up at once.
LOCK_TIMEOUT_SEC = 60

SCHEMA = """
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    hash BLOB NOT NULL
);
CREATE TABLE symbols (
    file_id INTEGER NOT NULL REFERENCES files(id),
    name TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    signature TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL
);
CREATE INDEX symbols_by_file ON symbols(file_id);
CREATE INDEX symbols_by_name ON symbols(name);
CREATE TABLE chunks (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL
);
CREATE INDEX chunks_by_file ON chunks(file_id);
CREATE VIRTUAL TABLE chunk_text USING fts5(
    names, path, words, text, tokenize = 'porter unicode61'
);
"""
TABLES = ("chunk_text", "chunks", "symbols", "files")


class Store:
    def __init__(self, database: Path):
        self.database = database

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        # It holds source code, so other users of this computer may not read it.
        os.chmod(self.database.parent, 0o700)

        connection = self._open()
        try:
            yield connection
        finally:
            connection.close()

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database, timeout=LOCK_TIMEOUT_SEC, isolation_level=None
        )
        try:
            if self._version(connection) != SCHEMA_VERSION:
                self._create_tables(connection)
        except BaseException:
            connection.close()
            raise
        return connection

    @staticmethod
    def _version(connection: sqlite3.Connection) -> int:
        return connection.execute("PRAGMA user_version").fetchone()[0]

    def _create_tables(self, connection: sqlite3.Connection) -> None:
        with transaction(connection):
            # Another agent may have done it while this one waited for the lock.
            if self._version(connection) == SCHEMA_VERSION:
                return
            for table in TABLES:
                connection.execute(f"DROP TABLE IF EXISTS {table}")
            for statement in SCHEMA.split(";"):
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def delete(self) -> None:
        for suffix in ("", "-journal"):
            Path(f"{self.database}{suffix}").unlink(missing_ok=True)


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[None]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def remove_file(connection: sqlite3.Connection, path: str) -> None:
    row = connection.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
    if row is None:
        return
    connection.execute(
        "DELETE FROM chunk_text WHERE rowid IN "
        "(SELECT id FROM chunks WHERE file_id = ?)",
        row,
    )
    connection.execute("DELETE FROM chunks WHERE file_id = ?", row)
    connection.execute("DELETE FROM symbols WHERE file_id = ?", row)
    connection.execute("DELETE FROM files WHERE id = ?", row)


def add_file(
    connection: sqlite3.Connection,
    path: str,
    mtime_ns: int,
    size: int,
    file_hash: bytes,
    parsed: ParsedFile,
) -> None:
    remove_file(connection, path)
    file_id = connection.execute(
        "INSERT INTO files (path, mtime_ns, size, hash) VALUES (?, ?, ?, ?)",
        (path, mtime_ns, size, file_hash),
    ).lastrowid

    connection.executemany(
        "INSERT INTO symbols VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                file_id,
                symbol.name,
                symbol.qualified_name,
                symbol.kind,
                symbol.signature,
                symbol.start_line,
                symbol.end_line,
            )
            for symbol in parsed.symbols
        ],
    )

    path_words = split_name(path)
    for chunk in parsed.chunks:
        chunk_id = connection.execute(
            "INSERT INTO chunks (file_id, symbol, kind, start_line, end_line) "
            "VALUES (?, ?, ?, ?, ?)",
            (file_id, chunk.symbol, chunk.kind, chunk.start_line, chunk.end_line),
        ).lastrowid
        connection.execute(
            "INSERT INTO chunk_text (rowid, names, path, words, text) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                chunk_id,
                f"{chunk.symbol} {split_name(chunk.symbol)}",
                path_words,
                split_names_in_code(chunk.text),
                chunk.text,
            ),
        )


def in_folder(folder: str) -> tuple[str, tuple[str, ...]]:
    """A condition for files.path: the file itself, or anything below the folder."""
    if folder in ("", "."):
        return "1", ()
    return (
        "(files.path = ? OR substr(files.path, 1, length(?) + 1) = ? || '/')",
        (folder, folder, folder),
    )


def read_symbols(
    connection: sqlite3.Connection, folder: str
) -> dict[str, list[Symbol]]:
    condition, values = in_folder(folder)
    files: dict[str, list[Symbol]] = {
        path: []
        for (path,) in connection.execute(
            f"SELECT path FROM files WHERE {condition} ORDER BY path", values
        )
    }
    for path, *symbol in connection.execute(
        "SELECT path, name, qualified_name, kind, signature, start_line, end_line "
        f"FROM symbols JOIN files ON files.id = file_id WHERE {condition} "
        "ORDER BY start_line, end_line DESC",
        values,
    ):
        files[path].append(Symbol(*symbol))
    return files
