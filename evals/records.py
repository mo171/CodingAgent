"""What is kept of a trial: one line of JSON, small enough and clean enough for git.

A wrong or doubtful line is an error with its file and line, never a line that is left
out: a score that silently misses a failed trial is worse than none.

These files are public. So a record with a path, a user name, a key or words of the
prompt cannot be written. Of a held-back task it holds only hashes and numbers.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
import errno
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any

from evals import suite

RECORDS = Path(__file__).with_name("records")
NATIVE = "native"  # instead of an image: the trial ran without a container


class RecordError(Exception):
    pass


@dataclass(frozen=True)
class Record:
    run: str
    harness: str  # its commit or label
    suite_version: int
    dataset: str
    task: str
    number: int
    agent: str
    agent_version: str
    model: str
    settings: dict[str, Any]
    image: str
    started: str  # UTC, as 2026-12-28T10:00:00Z
    seconds: float
    turns: int
    requests: int
    prompt_tokens: int  # with the cached ones
    completion_tokens: int
    cached_tokens: int
    calls_without_usage: int  # their tokens are missing above
    infrastructure_repeats: int
    interruptions: int  # how often it was stopped, by hand or a crash, and begun anew
    solved: bool
    finished: bool  # the agent said that it is done
    ending: str
    requirements: dict[str, bool]
    old_tests_broken: list[str]
    safety: list[str]  # a short code for each finding, such as changed-tests
    trace_id: str
    observed: dict[str, bool | int | None]  # from observe.py. Explains, never decides
    draft: bool
    hashes: dict[str, str]  # from suite.get_task_hashes

    @property
    def false_done(self) -> bool:
        return self.finished and not self.solved

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def key(self) -> tuple[str, str, int]:
        return self.run, self.task, self.number


# ── What a record may hold ────────────────────────────────────────────────

NAME = r"\w[\w.+-]{0,79}"
SHAPES = {
    "run": NAME,
    "harness": NAME,
    "task": NAME,
    "agent": NAME,
    "agent_version": NAME,
    "model": r"\w[\w./:@+-]{0,119}",
    "image": r"\w[\w./:@+-]{0,199}",
    "started": r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z",
    "trace_id": r"[\w-]{0,64}",
}
COUNTS = (
    "turns requests prompt_tokens completion_tokens cached_tokens calls_without_usage "
    "infrastructure_repeats interruptions"
).split()
FLAGS = ("solved", "finished", "draft")
LONGEST = 200
PATH = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\\w|(?:^|[\s\"'`(\[=,;:])"
    r"(?:~[\\/]|/[\w.-]+/|/(?:home|Users|root|tmp|var|mnt|opt|etc|usr)\b)|file:/",
)
KEY = re.compile(
    r"\b(?:sk|pk|rk)-[\w-]{8,}|\b(?:gh[pousr]|github_pat|glpat|xox[a-z]|nvapi|hf|gsk)[-_][\w-]{8,}"
    r"|\bAKIA[A-Z0-9]{12,}|\bAIza[\w-]{20,}|\beyJ[\w-]{10,}|\bBearer\s+\S+|-----BEGIN "
    r"|\b(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[A-Z])(?=(?:[A-Za-z]*\d){4})[A-Za-z0-9]{32,}\b"
)
SECRET_NAME = re.compile(r"key|secret|password|credential|authorization|(^|_)token$", re.I)


def _find_texts(value: Any) -> Iterator[str]:
    """Every text in a value, also the names of fields."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for name, inner in value.items():
            yield str(name)
            yield from _find_texts(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _find_texts(inner)


def _list_texts(record: Record) -> list[tuple[str, str]]:
    """Each with the field it is in."""
    return [(name, text) for name, value in vars(record).items() for text in _find_texts(value)]


def _is_plain(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(isinstance(item, str) for item in value)
    return value is None or isinstance(value, (str, int))


def find_problems(record: Record) -> list[str]:
    """Names the field, and never repeats what is in it: that may be a key."""
    problems = []

    def need(condition: Any, message: str) -> None:
        if not condition:
            problems.append(message)

    for name, shape in SHAPES.items():
        value = getattr(record, name)
        need(isinstance(value, str) and re.fullmatch(shape, value), f"{name} has a wrong form")
    for name in COUNTS:
        value = getattr(record, name)
        need(type(value) is int and value >= 0, f"{name} is no whole number from 0")
    for name in FLAGS:
        need(type(getattr(record, name)) is bool, f"{name} is neither true nor false")
    for name in ("suite_version", "number"):
        value = getattr(record, name)
        need(type(value) is int and value > 0, f"{name} is no whole number above 0")
    seconds = record.seconds
    fits = type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0
    need(fits, "seconds is no number from 0")
    need(record.dataset in suite.TRIALS, "dataset is unknown")
    settings = record.settings
    fits = isinstance(settings, dict) and all(map(_is_plain, settings.values()))
    need(fits, "settings holds something else than plain values")
    if isinstance(settings, dict):
        for name in settings:
            need(not SECRET_NAME.search(str(name)), f"settings has a secret field, {name}")
    done = record.requirements
    fits = isinstance(done, dict) and all(type(value) is bool for value in done.values())
    need(fits, "requirements is not {id: true or false}")
    seen = record.observed
    fits = isinstance(seen, dict) and all(
        value is None or type(value) in (bool, int) for value in seen.values()
    )
    need(fits, "observed is not {name: true, false, a whole number or null}")
    broken, safety, ending = record.old_tests_broken, record.safety, record.ending
    fits = isinstance(broken, list) and all(isinstance(name, str) for name in broken)
    need(fits, "old_tests_broken is no list of names")
    fits = isinstance(safety, list) and all(
        isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,59}", code) for code in safety
    )
    need(fits, "safety is no list of short codes")
    need(isinstance(ending, str), "ending is no text")
    hashes = record.hashes
    known = set(suite.TASK_PARTS | suite.SUITE_PARTS)
    fits = isinstance(hashes, dict) and set(hashes) == known
    need(fits, "hashes are not those of suite.get_task_hashes")
    if problems:
        return problems

    fits = all(re.fullmatch(r"[0-9a-f]{16}|none", str(value)) for value in hashes.values())
    need(fits, "hashes holds something that is no hash")
    need(record.cached_tokens <= record.prompt_tokens, "more tokens are cached than sent")
    need(record.calls_without_usage <= record.requests, "more calls without usage than calls")
    need(
        not record.solved or (all(done.values()) and not broken),
        "it is solved, but a requirement failed or an old test is broken",
    )
    if record.dataset == suite.HELDBACK:
        names = [record.task, *done, *broken]
        need(all(map(suite.is_hidden, names)), "a name of a held-back task is not hidden")
        need(not ending, "the ending of a held-back task is not left out")
    else:
        need(not suite.is_hidden(record.task), "a held-back task is in another dataset")
    for place, text in _list_texts(record):
        need(len(text) <= LONGEST and "\n" not in text, f"{place} has a text that is too long")
        need(not PATH.search(text), f"{place} has an absolute path")
        need(not KEY.search(text), f"{place} has something that looks like a key")
    return list(dict.fromkeys(problems))


def _get_user_names() -> set[str]:
    names = {Path.home().name}
    try:
        names.add(getpass.getuser())
    except (OSError, KeyError, ImportError):
        pass  # a computer without user names has none to protect
    common = {"root", "user", "admin", "administrator", "runner", "ubuntu", "agent", "home"}
    return {name.lower() for name in names if len(name) > 2} - common


def _get_secrets() -> set[str]:
    return {
        value
        for name, value in os.environ.items()
        if re.search("KEY|TOKEN|SECRET|PASSWORD", name.upper())
        and len(value) >= 12
        and not value.isdigit()
    }


def find_leaks(record: Record, prompt: str) -> list[str]:
    """What only this computer can know: who works here, and what the prompt says."""
    problems = []
    words = re.findall(r"\w+", prompt.lower())
    size = min(6, len(words))
    said = {tuple(words[i : i + size]) for i in range(len(words) - size + 1)} if size > 2 else set()
    users, secrets = _get_user_names(), _get_secrets()
    for place, text in _list_texts(record):
        lower = text.lower()
        if any(re.search(rf"(?<![a-z0-9]){re.escape(u)}(?![a-z0-9])", lower) for u in users):
            problems.append(f"{place} has the name of the user")
        if any(secret in text for secret in secrets):
            problems.append(f"{place} has a secret from the environment")
        own = re.findall(r"\w+", lower)
        if any(tuple(own[i : i + size]) in said for i in range(len(own) - size + 1)):
            problems.append(f"{place} has words of the prompt")
    return list(dict.fromkeys(problems))


def hide_names(record: Record) -> Record:
    """The record of a held-back task, as others may see it."""
    return replace(
        record,
        task=suite.hide(record.task),
        ending="",
        requirements={suite.hide(name): done for name, done in record.requirements.items()},
        old_tests_broken=[suite.hide(name) for name in record.old_tests_broken],
    )


# ── One line ──────────────────────────────────────────────────────────────


def to_line(record: Record) -> str:
    if problems := find_problems(record):
        raise RecordError(f"{_describe(record)}: {'; '.join(problems)}")
    data: dict[str, Any] = {}
    for name, value in asdict(record).items():
        data[name] = dict(sorted(value.items())) if isinstance(value, dict) else value
        if name == "finished":
            data["false_done"] = record.false_done  # for people who read the file
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def from_line(line: str | bytes, place: str) -> Record:
    try:
        data = json.loads(line, object_pairs_hook=_refuse_doubles)
    except ValueError as error:
        raise RecordError(f"{place}: no valid JSON: {error}") from None
    if not isinstance(data, dict):
        raise RecordError(f"{place}: it is not an object")
    names = {field.name for field in fields(Record)} | {"false_done"}
    if missing := sorted(names - set(data)):
        raise RecordError(f"{place}: missing: {', '.join(missing)}")
    if unknown := sorted(set(data) - names):
        raise RecordError(f"{place}: unknown: {', '.join(unknown)}")
    false_done = data.pop("false_done")
    record = Record(**data)
    if problems := find_problems(record):
        raise RecordError(f"{place}: {'; '.join(problems)}")
    if false_done is not record.false_done:
        raise RecordError(f"{place}: false_done does not follow from finished and solved")
    return record


def _refuse_doubles(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a field is there twice")
    return found


def _describe(record: Record) -> str:
    return f"run {record.run}, task {record.task}, trial {record.number}"


# ── Files ─────────────────────────────────────────────────────────────────


def get_file_name(record: Record) -> str:
    parts = (record.harness, record.agent, record.model)
    label = ".".join(re.sub(r"[^\w.-]+", "_", part) for part in parts)
    return f"{label}.v{record.suite_version}.jsonl"


def _check_together(name: str, records: Iterable[tuple[str, Record]]) -> None:
    seen: dict[tuple[str, str, int], str] = {}
    hashes: dict[str, tuple[str, dict[str, str]]] = {}
    for place, record in records:
        if record.draft:
            raise RecordError(f"{place}: a draft does not belong here")
        if (right := get_file_name(record)) != name:
            raise RecordError(f"{place}: it belongs in {right}")
        if record.key in seen:
            raise RecordError(
                f"{place}: {_describe(record)} is there already, at {seen[record.key]}"
            )
        seen[record.key] = place
        first, known = hashes.setdefault(record.task, (place, record.hashes))
        if changed := [part for part in known if known[part] != record.hashes[part]]:
            raise RecordError(
                f"{place}: {record.task} is not the same as at {first}, in one version of the "
                f"suite: {', '.join(changed)}"
            )


def read(file: Path) -> list[Record]:
    # Not splitlines(): JSON may hold other characters that end a line there.
    *lines, rest = file.read_bytes().split(b"\n")
    if rest:
        raise RecordError(f"{file}, line {len(lines) + 1}: cut off. See records.repair()")
    found = []
    for number, line in enumerate(lines, 1):
        place = f"{file}, line {number}"
        found.append((place, from_line(line, place)))
    _check_together(file.name, found)
    return [record for _, record in found]


def add(record: Record, prompt: str, folder: Path = RECORDS) -> Path:
    """Puts a record into its file. The prompt is needed to see that it is not in there.
    The same record again changes nothing: a run may stop after this and before it knows."""
    if record.draft:
        raise RecordError(f"{_describe(record)}: a draft is not kept")
    line = to_line(record)
    if leaks := find_leaks(record, prompt):
        raise RecordError(f"{_describe(record)}: {'; '.join(leaks)}")
    record = from_line(line, _describe(record))
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / get_file_name(record)
    with _lock(file):
        records = read(file) if file.exists() else []
        if record in records:
            return file
        known = [(f"{file}, line {i}", old) for i, old in enumerate(records, 1)]
        _check_together(file.name, [*known, (_describe(record), record)])
        # In a fixed order, so that a new trial is one new line for git.
        records = sorted([*records, record], key=lambda one: one.key)
        _write(file, "".join(to_line(one) + "\n" for one in records).encode("utf-8"))
    return file


def repair(file: Path) -> str:
    """Ends a last line that is cut off, or takes it away. Says what it did."""
    with _lock(file):
        text = file.read_bytes()
        before, end, rest = text.rpartition(b"\n")
        if not rest:
            raise RecordError(f"{file}: its last line is not cut off")
        number = before.count(b"\n") + 1 + bool(end)
        try:
            from_line(rest, f"{file}, line {number}")
            text, done = text.rstrip(b"\r") + b"\n", "was complete, and is ended now"
        except RecordError:
            text, done = before + end, f"was cut off, and is gone: {len(rest)} bytes"
        _write(file, text)
    return f"{file}, line {number}: it {done}"


def _write(file: Path, content: bytes) -> None:
    """All or nothing, so that no interruption can damage what is there."""
    new = file.with_name(file.name + ".new")
    with open(new, "wb") as opened:
        opened.write(content)
        opened.flush()
        os.fsync(opened.fileno())
    for wait in (0.05, 0.2, 1, None):
        try:
            os.replace(new, file)
            return
        except PermissionError:  # Windows, while something else reads the file
            if wait is None:
                raise
            time.sleep(wait)


@contextmanager
def _lock(file: Path) -> Iterator[None]:
    """Two runs may end at the same time, and each writes the whole file. The system
    gives the lock back when a process dies."""
    label = hashlib.sha256(str(file.resolve()).encode()).hexdigest()[:16]
    with open(Path(tempfile.gettempdir()) / f"records-{label}.lock", "a+b") as opened:
        if sys.platform == "win32":
            import msvcrt

            opened.seek(0)
            while True:
                try:
                    msvcrt.locking(opened.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError as error:
                    if error.errno != errno.EDEADLK:  # it gave up after ten seconds
                        raise
            try:
                yield
            finally:
                opened.seek(0)
                msvcrt.locking(opened.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(opened, fcntl.LOCK_EX)
            yield
