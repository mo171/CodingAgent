"""The queue between the local files and Langfuse, in one SQLite file.

What is sent is written here first, byte for byte. A repeated attempt sends the same
bytes, and what was acknowledged is never sent again. Only one exporter may use it.

An attempt without a clear answer is "unsure": it may have arrived. Langfuse shows a step
twice that comes again after a while, so somebody has to look before it is repeated.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import gzip
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any

from evals.monitor.clock import Clock
from evals.monitor.privacy import Admitted
from evals.monitor.spans import unwrap, wrap

logger = logging.getLogger(__name__)

MAX_BATCH = 100
# Langfuse takes 5 MB. The rest is for a count that differs from ours.
MAX_BYTES = 2_500_000
# So long after an unclear attempt a step can be seen if it has arrived. 12 were enough.
SEEN_AFTER = 20
WAITING, DONE, REFUSED, SPLIT = "waiting", "done", "refused", "split"

TABLES = """
create table if not exists payloads (
    id integer primary key, kind text, trace text, body blob, entries integer, state text,
    attempts integer default 0, next real default 0, month text, problem text default ''
);
create index if not exists open_payloads on payloads (state, kind, next);
create table if not exists queued (id text primary key, payload integer);
create table if not exists traces (
    id text primary key, trial text, folder text, state text, about text default '{}'
);
create table if not exists counted (month text, kind text, units integer, primary key (month, kind));
create table if not exists counted_traces (id text primary key);
create table if not exists facts (name text primary key, value text);
"""


class AlreadyRunning(Exception):
    pass


@dataclass(frozen=True)
class Payload:
    id: int
    kind: str
    trace: str
    body: bytes
    entries: int
    attempts: int
    unsure: bool = False


def pack(kind: str, entries: list[dict[str, Any]]) -> bytes:
    content = wrap(entries) if kind == "spans" else entries
    text = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    # Without the time of packing the same content always gives the same bytes.
    return gzip.compress(text.encode("utf-8", "replace"), mtime=0)


def unpack(kind: str, body: bytes) -> list[dict[str, Any]]:
    content = json.loads(gzip.decompress(body))
    return unwrap(content) if kind == "spans" else content


class Outbox:
    def __init__(self, folder: Path, clock: Clock | None = None):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.refused_file = folder / "refused.jsonl"
        self._clock = clock or Clock()
        self._lock: sqlite3.Connection | None = None
        self._db = sqlite3.connect(folder / "outbox.sqlite", isolation_level=None, timeout=10)
        self._db.execute("pragma journal_mode=wal")
        self._db.executescript(TABLES)
        columns = {row[1] for row in self._db.execute("pragma table_info(payloads)")}
        if "unsure" not in columns:  # a queue from before 28 Dec 2026
            self._db.execute("alter table payloads add column unsure integer default 0")

    def lock(self) -> None:
        """The system frees it when the process ends, however it ends."""
        lock = sqlite3.connect(self.folder / "exporter.lock", isolation_level=None, timeout=0)
        try:
            lock.execute("begin exclusive")
        except sqlite3.OperationalError:
            lock.close()
            raise AlreadyRunning(
                f"Another exporter already works with {self.folder}. Two of them would send twice"
            ) from None
        self._lock = lock
        # Begun, but no answer noted: the exporter was killed in the middle.
        self._db.execute(
            "update payloads set next = ?, unsure = 1 "
            "where state = ? and attempts > 0 and problem = '' and unsure = 0",
            (self._clock.now() + SEEN_AFTER, WAITING),
        )

    def close(self) -> None:
        self._db.close()
        if self._lock:
            self._lock.close()
            self._lock = None

    @contextmanager
    def _change(self) -> Iterator[None]:
        """All or nothing, also if the process is killed in the middle."""
        self._db.execute("begin immediate")
        try:
            yield
        except BaseException:
            self._db.execute("rollback")
            raise
        self._db.execute("commit")

    # ── Putting in ────────────────────────────────────────

    def put(self, admitted: Admitted) -> int:
        """Returns how many entries are new."""
        if not isinstance(admitted, Admitted):
            raise TypeError("Only what passed the gate may enter the outbox")
        if admitted.kind not in ("spans", "scores"):
            raise ValueError(f"The outbox does not send {admitted.kind}")
        new = []
        with self._change():
            for id, entry in zip(admitted.ids, admitted.entries, strict=True):
                name = f"{admitted.trace_id}/{id}"
                added = self._db.execute("insert or ignore into queued values (?, null)", (name,))
                if added.rowcount:
                    new.append((name, entry))
            for batch in _split(new):
                self._add(admitted.kind, admitted.trace_id, batch)
        return len(new)

    def _add(self, kind: str, trace: str, batch: list[tuple[str, dict[str, Any]]]) -> None:
        body = pack(kind, [entry for _, entry in batch])
        added = self._db.execute(
            "insert into payloads (kind, trace, body, entries, state) values (?, ?, ?, ?, ?)",
            (kind, trace, body, len(batch), WAITING),
        )
        self._db.executemany(
            "update queued set payload = ? where id = ?",
            [(added.lastrowid, name) for name, _ in batch],
        )

    # ── Taking out ────────────────────────────────────────

    def next(self, kind: str, now: float) -> Payload | None:
        row = self._db.execute(
            "select id, kind, trace, body, entries, attempts, unsure from payloads "
            "where state = ? and kind = ? and next <= ? order by next, id limit 1",
            (WAITING, kind, now),
        ).fetchone()
        return Payload(*row) if row else None

    def begin(self, payload: Payload) -> None:
        """Count it before the first attempt: afterwards it may be there without our knowing."""
        month = self._clock.month()
        with self._change():
            counted = self._db.execute(
                "select month from payloads where id = ?", (payload.id,)
            ).fetchone()[0]
            if counted is None:
                self._count(month, payload.kind, payload.entries)
                self._db.execute("update payloads set month = ? where id = ?", (month, payload.id))
                if payload.kind == "spans":
                    added = self._db.execute(
                        "insert or ignore into counted_traces values (?)", (payload.trace,)
                    )
                    self._count(month, "traces", added.rowcount)
            self._db.execute(
                "update payloads set attempts = attempts + 1, problem = '' where id = ?", (payload.id,)
            )

    def _count(self, month: str, kind: str, units: int) -> None:
        self._db.execute(
            "insert into counted values (?, ?, ?) "
            "on conflict (month, kind) do update set units = units + excluded.units",
            (month, kind, units),
        )

    def units(self, month: str) -> dict[str, int]:
        rows = self._db.execute("select kind, units from counted where month = ?", (month,))
        return {"traces": 0, "spans": 0, "scores": 0} | dict(rows.fetchall())

    def accept(self, payload: Payload, problem: str = "") -> None:
        """The body is not needed any more. `problem`: a part of it was not taken."""
        if problem:
            self._write_refused(payload, problem)
        self._db.execute(
            "update payloads set state = ?, body = x'', problem = ? where id = ?",
            (DONE, problem, payload.id),
        )

    def retry(self, payload: Payload, at: float, problem: str, unsure: bool = False) -> None:
        """Once unsure, always unsure, until somebody has looked."""
        self._db.execute(
            "update payloads set next = ?, problem = ?, unsure = max(unsure, ?) where id = ?",
            (at, problem, unsure, payload.id),
        )

    def keep_missing(self, payload: Payload, there: set[str]) -> None:
        """Somebody has looked: only the steps that are not `there` have to go again."""
        entries = unpack(payload.kind, payload.body)
        missing = [entry["spanId"] not in there for entry in entries]
        with self._change():
            if all(missing):
                self._db.execute("update payloads set unsure = 0 where id = ?", (payload.id,))
                return
            if any(missing):
                batch = [pair for pair, gone in zip(self._name(payload, entries), missing, strict=True) if gone]
                self._add(payload.kind, payload.trace, batch)
                self._uncount(payload, len(batch))
            self._db.execute(
                "update payloads set state = ?, body = x'', problem = '', entries = ? where id = ?",
                (DONE, missing.count(False), payload.id),
            )

    def _name(
        self, payload: Payload, entries: list[dict[str, Any]]
    ) -> list[tuple[str, dict[str, Any]]]:
        names = self._db.execute(
            "select id from queued where payload = ? order by rowid", (payload.id,)
        )
        return [(name, entry) for (name,), entry in zip(names.fetchall(), entries, strict=True)]

    def refuse(self, payload: Payload, problem: str) -> None:
        """For good. If it holds several entries, the good ones among them get through."""
        entries = unpack(payload.kind, payload.body)
        if len(entries) == 1:
            self._write_refused(payload, problem)
        with self._change():
            self._uncount(payload, payload.entries)
            if len(entries) == 1:
                self._db.execute(
                    "update payloads set state = ?, problem = ? where id = ?",
                    (REFUSED, problem, payload.id),
                )
                return
            batch = self._name(payload, entries)
            middle = len(batch) // 2
            self._add(payload.kind, payload.trace, batch[:middle])
            self._add(payload.kind, payload.trace, batch[middle:])
            self._db.execute(
                "update payloads set state = ?, body = x'', problem = ? where id = ?",
                (SPLIT, problem, payload.id),
            )

    def wait_again(self) -> int:
        """What was refused gets another chance, because somebody has found the reason."""
        done = self._db.execute(
            "update payloads set state = ?, next = 0, month = null, problem = '' where state = ?",
            (WAITING, REFUSED),
        )
        return done.rowcount

    def _uncount(self, payload: Payload, units: int) -> None:
        month = self._db.execute(
            "select month from payloads where id = ?", (payload.id,)
        ).fetchone()[0]
        if month:
            self._count(month, payload.kind, -units)

    def _write_refused(self, payload: Payload, problem: str) -> None:
        line = {
            "problem": problem,
            "kind": payload.kind,
            "trace": payload.trace,
            "payload": payload.id,
            "entries": unpack(payload.kind, payload.body),
        }
        with open(self.refused_file, "a", encoding="utf-8") as file:
            file.write(json.dumps(line, ensure_ascii=False) + "\n")
        logger.error(f"Langfuse did not take it all: {problem}. See {self.refused_file}")

    def state(self) -> dict[str, dict[str, int]]:
        """How many entries of each kind are in which state."""
        rows = self._db.execute(
            "select kind, state, sum(entries) from payloads where state != ? group by kind, state",
            (SPLIT,),
        )
        found: dict[str, dict[str, int]] = {"spans": {}, "scores": {}}
        for kind, state, entries in rows:
            found[kind][state] = entries
        return found

    def waiting(self, kind: str) -> int:
        return self.state()[kind].get(WAITING, 0)

    def last_problem(self) -> str:
        row = self._db.execute(
            "select problem from payloads where state = ? and problem != '' order by id limit 1",
            (WAITING,),
        ).fetchone()
        return row[0] if row else ""

    # ── What is known about trials and the server ─────────

    def open_trace(self, id: str, trial: str, folder: str, about: dict[str, Any]) -> None:
        self._db.execute(
            "insert or ignore into traces values (?, ?, ?, 'open', ?)",
            (id, trial, folder, json.dumps(about, ensure_ascii=False)),
        )

    def end_trace(self, id: str) -> None:
        self._db.execute("update traces set state = 'ended' where id = ?", (id,))

    def trace_state(self, id: str) -> str | None:
        row = self._db.execute("select state from traces where id = ?", (id,)).fetchone()
        return row[0] if row else None

    def open_traces(self, folder: str) -> dict[str, dict[str, Any]]:
        rows = self._db.execute(
            "select id, about from traces where folder = ? and state = 'open'", (folder,)
        )
        return {id: json.loads(about) for id, about in rows}

    def trials(self) -> dict[str, str]:
        return dict(self._db.execute("select id, trial from traces").fetchall())

    def remember(self, name: str, value: Any) -> None:
        self._db.execute(
            "insert or replace into facts values (?, ?)", (name, json.dumps(value, ensure_ascii=False))
        )

    def recall(self, name: str) -> Any:
        row = self._db.execute("select value from facts where name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else None


def _split(entries: list[tuple[str, dict[str, Any]]]) -> Iterator[list[tuple[str, dict[str, Any]]]]:
    batch: list[tuple[str, dict[str, Any]]] = []
    size = 0
    for name, entry in entries:
        length = len(json.dumps(entry, ensure_ascii=False).encode("utf-8", "replace"))
        if batch and (len(batch) == MAX_BATCH or size + length > MAX_BYTES):
            yield batch
            batch, size = [], 0
        batch.append((name, entry))
        size += length
    if batch:
        yield batch
