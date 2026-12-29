"""What may leave this computer. `Gate` is the only way into the queue and to the server.

It lets through only known projects and no held-back task, takes out secrets and personal
paths, and then shortens long texts. In this order: a secret cut in half is no longer found.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
import getpass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from typing import Any

import tomli

from evals.monitor.spans import About, Span, to_json, to_otlp

logger = logging.getLogger(__name__)

# Everything else is refused. A new project is a decision of the user.
# Named as in projects.json. The second is this project too, for tasks that need Windows.
ALLOWED = frozenset({"codingagent", "codingagent-windows", "mcp-mifosx", "DevoGraph"})
MAX_TEXT = 20_000
MAX_FIELD = 80_000
SECRET = "[secret]"

# "pass" only as a word of its own: "passed" and "bypass" say nothing.
SENSITIVE = (
    r"(?:key|token|secret|password|passwd|passphrase|pgpass|credential"
    r"|(?<![A-Za-z])pass(?![A-Za-z]))"
)
SENSITIVE_NAME = re.compile(rf"{SENSITIVE}|cookie|authorization", re.IGNORECASE)
START = r"(?<![A-Za-z0-9])"
# Forms that say by themselves what they are.
KNOWN_FORMS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(START + r"(?:nvapi-|sk-lf-|pk-lf-|sk-)[\w-]{6,}"),
    re.compile(START + r"(?:gh[a-z]_|github_pat_|(?:sk|rk|pk)_(?:live|test)_)\w{10,}"),
    re.compile(START + r"(?:glpat-|xox[a-z]-|AIza)[\w-]{10,}"),
    # A name such as hf_hub_download has another underscore.
    re.compile(START + r"(?:hf|gsk|npm)_[A-Za-z0-9]{16,}"),
    re.compile(START + r"(?:AKIA|ASIA)[0-9A-Z]{12,}"),
    re.compile(START + r"eyJ[\w-]{8,}\.[\w-]+(?:\.[\w-]+)?"),
    re.compile(r"(?i)(?<=bearer )\s*[\w.~+/=-]{6,}"),
    # "Basic understanding" is no secret.
    re.compile(r"(?<=[Bb]asic )\s*(?=[\w+/-]*[A-Z0-9=])[\w+/-]{8,}={0,2}"),
    re.compile(r"(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"),
]
# In JSON inside JSON an end of line is written as \n, and a quote as \".
END_OF_LINE = r"(?:\\+r)?\\+n|\r?\n"
END_OF_QUOTE = r"\\*[\"'](?=\s|[,}\])]|\\|\Z)"
# The whole rest of the line: a header can hold several secrets.
HEADER = re.compile(
    r"(?i)(?P<name>authorization|cookie)(?P<sign>\\*[\"']?\s{0,3}:\s{0,3}\\*[\"']?)"
    r"(?!(?:str|bytes|dict|Optional|None)\b)"
    rf"(?P<text>(?:(?!{END_OF_LINE}|{END_OF_QUOTE}).)+)"
)
LOGIN = re.compile(
    r"(?P<before>\bcurl\b[^\n|;]{0,400}?\s(?:-[A-Za-z]{0,6}u\s*|--(?:proxy-)?user[ =]\s*))"
    r"(?:(?P<quote>\\*[\"'])[^\"'\\\s:]+:.+?(?P=quote)|[^\s\"'\\:]+:[^\s\"'\\]+)"
)
OPTION = re.compile(
    rf"(?i)(?P<before>(?<![\w-])--[\w-]{{0,30}}?{SENSITIVE}[\w-]{{0,30}} {{1,3}})(?!-)\\*[\"']?[^\s\"'\\]+"
)


def _make_block(line_end: str, character: str) -> re.Pattern[str]:
    """YAML writes a long value below its name, further to the right."""
    name = rf"[\w.-]{{0,60}}?{SENSITIVE}[\w-]{{0,40}}[\"']?:[ \t]*"
    folded = rf"[|>][+-]?\d?[ \t]*(?:{line_end})(?:(?P=left)[ \t]+{character}*(?:{line_end}|\Z)|[ \t]*(?:{line_end}))+"
    single = rf"(?:{line_end})(?P=left)[ \t]+(?!- )[^\s:#\\]+[ \t]*(?={line_end}|\Z|\\*\")"
    return re.compile(
        rf"(?im)(?P<before>(?:^|(?<=\\n))(?P<left>[ \t]*)(?:- )?[\"']?{name})(?:(?P<folded>{folded})|{single})"
    )


BLOCKS = [_make_block(r"\r?\n", r"[^\r\n]"), _make_block(r"(?:\\+r)?\\+n", r"[^\\\"\n]")]
# name = value, "name": "value" also inside a JSON text, name: type = value
ASSIGNMENT = re.compile(
    # Without what stands before the word: trying each beginning of a long text takes seconds.
    rf"(?i)(?P<name>{SENSITIVE}[\w-]{{0,40}})"
    r"(?P<sign>[\\\"'\]]{0,6}(?:[ \t]{0,3}:[ \t]{0,3}[\w.\[\]| ]{1,40}?[ \t]{0,3}=[ \t]{0,3}"
    r"|[ \t]{0,3}(?::=|=>|={1,3}|!=|:)[ \t]{0,3}))"
    # Without its second quote it was cut off, and goes to the end of the line.
    r"(?:(?P<quote>\\*[\"'])(?P<text>.+?)(?:(?P=quote)|(?=\n)|\Z)|(?P<plain>[^\s\"',;)\]}\\]+))"
)
WORDS = {"str", "int", "bool", "bytes", "float", "none", "true", "false", "null", "undefined", "lambda"}
CALL = re.compile(r"[A-Za-z_][\w.]*[(\[]")
DOTTED = re.compile(r"[A-Za-z_]+(?:\.[A-Za-z_]+)+")
COUNT = re.compile(r"[\d_.]+|[A-Za-z_]+")
EMAIL = re.compile(r"(?<![\w.+-])(?!git@)[\w.+-]{1,64}@(?:[\w-]{1,63}\.){1,5}[A-Za-z]{2,}\b")
HOME = re.compile(
    r"(?:(?<![A-Za-z])(?:[A-Za-z]:|/mnt/[a-z]|/[a-z])[\\/]{1,4}[Uu]sers|(?<![\w.])/Users|(?<![\w.])/home)"
    r"[\\/]{1,4}[^\\/\s\"':;,<>|)\]}]+"
)
# As the name of a user they say nothing, and as words they are everywhere.
COMMON_USERS = {"root", "user", "admin", "agent", "runner", "test", "home", "app", "python"}


class Refused(Exception):
    """This must not be sent."""


@dataclass(frozen=True)
class Admitted:
    """Something that passed the gate. Only `Gate` makes them."""

    kind: str  # "spans", "scores" or "item"
    project: str
    trace_id: str
    entries: list[dict[str, Any]]
    ids: list[str]  # one for each entry: what was queued once is not queued again


@dataclass
class _Notes:
    hashes: list[str] = field(default_factory=list)


class Masker:
    def __init__(self, secrets: Iterable[str] = (), home: Path | None = None, user: str = ""):
        known = {secret for secret in secrets if len(secret) >= 6}
        known |= {json.dumps(secret)[1:-1] for secret in known}
        self._secrets = sorted(known, key=len, reverse=True)
        self._homes = []
        if home is not None and len(home.parts) > 1:
            parts = [re.escape(part.strip("\\/")) for part in home.parts]
            self._homes.append(re.compile(r"[\\/]{1,4}".join(filter(None, parts)), re.IGNORECASE))
        self._user = None
        if len(user) >= 3 and user.lower() not in COMMON_USERS:
            word = rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])"
            self._user = re.compile(word, re.IGNORECASE)

    def text(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, SECRET)
        for pattern in KNOWN_FORMS:
            text = pattern.sub(SECRET, text)
        text = HEADER.sub(rf"\g<name>\g<sign>{SECRET}", text)
        text = LOGIN.sub(rf"\g<before>{SECRET}", text)
        for block in BLOCKS:
            text = block.sub(_mask_block, text)
        text = OPTION.sub(rf"\g<before>{SECRET}", text)
        text = ASSIGNMENT.sub(_mask_assignment, text)
        text = EMAIL.sub("[email]", text)
        for home in self._homes:
            text = home.sub("~", text)
        text = HOME.sub("~", text)
        return self._user.sub("[user]", text) if self._user else text

    def clean(self, value: Any, notes: _Notes, secret: bool = False) -> Any:
        """`secret`: it belongs to a name such as "password"."""
        if isinstance(value, str):
            return SECRET if secret and value else _shorten(self.text(value), value, MAX_TEXT, notes)
        if isinstance(value, dict):
            found: dict[str, Any] = {}
            for key, inner in value.items():
                name = self.text(str(key))
                while name in found:
                    name += "'"
                found[name] = self.clean(inner, notes, _is_secret(str(key), inner))
            return found
        if isinstance(value, (list, tuple)):
            return [self.clean(inner, notes, secret) for inner in value]
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return SECRET if secret else value
        return self.clean(str(value), notes, secret)

    def field(self, value: Any, notes: _Notes) -> Any:
        """An input or output: many short texts can be too long as well."""
        cleaned = self.clean(value, notes)
        text = to_json(cleaned)
        if len(text) <= MAX_FIELD:
            return cleaned
        return _shorten(text, to_json(value), MAX_TEXT, notes)


def _is_secret(name: str, value: Any) -> bool:
    if not SENSITIVE_NAME.search(name):
        return False
    counts = isinstance(value, (int, float)) and "tokens" in name.lower()
    return not counts


def _mask_block(found: re.Match[str]) -> str:
    if not found["folded"]:
        return f"{found['before']}{SECRET}"
    escaped = "\\n" in found["folded"] and "\n" not in found["folded"]
    return f"{found['before']}{SECRET}" + ("\\n" if escaped else "\n")


def _mask_assignment(found: re.Match[str]) -> str:
    value = found["text"] or found["plain"]
    if value.startswith(SECRET[:-1]) or (found["plain"] and _is_code(found)):
        return found[0]
    quote = found["quote"] or ""
    return f"{found['name']}{found['sign']}{quote}{SECRET}{quote}"


def _is_code(found: re.Match[str]) -> bool:
    """A name or a call is no secret, but says where one comes from."""
    name, sign, value = found["name"], found["sign"].strip(), found["plain"]
    if value.lower() in WORDS:
        return True
    # "PASS: name" is what a test prints. SMTP_PASS is not.
    alone = found.start() == 0 or found.string[found.start() - 1] not in "_-"
    if name in ("PASS", "Pass") and sign == ":" and alone:
        return True
    if "tokens" in name.lower() and COUNT.fullmatch(value):
        return True
    # A file with settings has no code: NAME=value and name: value
    if name.isupper() or sign == ":":
        return False
    return bool(CALL.match(value) or DOTTED.fullmatch(value))


def _shorten(masked: str, original: str, limit: int, notes: _Notes) -> str:
    if len(masked) <= limit:
        return masked
    digest = hashlib.sha256(original.encode("utf-8", "replace")).hexdigest()
    notes.hashes.append(digest)
    head, tail = limit * 2 // 3, limit // 3
    left_out = len(masked) - head - tail
    return f"{masked[:head]}\n[... {left_out} characters left out ...]\n{masked[-tail:]}"


class Gate:
    """`allowed` can only be made smaller by a caller, never larger."""

    def __init__(self, masker: Masker, allowed: Iterable[str] = ALLOWED):
        self._masker = masker
        self._allowed = ALLOWED & frozenset(allowed)

    def _check(self, project: Any) -> str:
        if not isinstance(project, str) or project not in self._allowed:
            shown = repr(project) if project else "without a name"
            raise Refused(
                f"The project {shown} is not in the list of projects that may be sent: "
                f"{', '.join(sorted(self._allowed))}"
            )
        return project

    def spans(self, project: Any, held_back: bool, about: About, spans: list[Span]) -> Admitted:
        self._check(project)
        if held_back:
            raise Refused("A held-back task stays on this computer. Only its scores are sent")
        about = self._clean_about(about)
        return Admitted(
            kind="spans",
            project=project,
            trace_id=about.trace_id,
            entries=[to_otlp(about, self._clean_span(span)) for span in spans],
            ids=[span.id for span in spans],
        )

    def scores(self, project: Any, trace_id: str, scores: list[dict[str, Any]]) -> Admitted:
        self._check(project)
        entries = [self._masker.clean(score, _Notes()) for score in scores]
        ids = [f"{s['id']}={hashlib.sha256(to_json(s).encode()).hexdigest()[:16]}" for s in entries]
        return Admitted("scores", project, trace_id, entries, ids)

    def item(self, project: Any, item: dict[str, Any]) -> Admitted:
        """One entry of a dataset. That a held-back one has no prompt is seen to here."""
        self._check(project)
        if item["metadata"].get("held_back") and set(item["input"]) != {"held_back"}:
            raise Refused(f"{item['id']} is held back, but would be sent with its prompt")
        cleaned = {"id": item["id"], "datasetName": item["datasetName"], "status": item["status"]}
        for name in ("input", "expectedOutput", "metadata"):
            cleaned[name] = self._masker.field(item[name], _Notes())
        return Admitted("item", project, "", [cleaned], [item["id"]])

    def _clean_about(self, about: About) -> About:
        def clean(value: Any) -> Any:
            return self._masker.clean(value, _Notes())

        experiment = about.experiment
        if experiment:
            experiment = replace(
                experiment,
                name=clean(experiment.name),
                metadata=clean(experiment.metadata),
                expected=clean(experiment.expected),
                description=clean(experiment.description),
            )
        return replace(
            about,
            name=clean(about.name),
            session=clean(about.session),
            release=clean(about.release),
            version=clean(about.version),
            tags=clean(about.tags),
            metadata=clean(about.metadata),
            experiment=experiment,
        )

    def _clean_span(self, span: Span) -> Span:
        notes = _Notes()
        cleaned = replace(
            span,
            name=self._masker.text(span.name),
            model=self._masker.text(span.model),
            input=self._masker.field(span.input, notes),
            output=self._masker.field(span.output, notes),
            status=self._masker.clean(span.status, notes)[:2_000],
            tags=self._masker.clean(span.tags, notes),
            parameters=self._masker.clean(span.parameters, notes),
        )
        metadata = self._masker.clean(span.metadata, notes)
        if span.source:
            metadata["local_file"] = self._masker.text(span.source)
        if notes.hashes:
            metadata["shortened"] = "yes, the full text is in local_file"
            metadata["full_text_sha256"] = " ".join(dict.fromkeys(notes.hashes))
        cleaned.metadata = metadata
        return cleaned


# ── The secrets of this computer ──────────────────────────────────────────


def find_secrets(files: Iterable[Path]) -> set[str]:
    """The values that must never appear, from the settings of the agent and the environment."""
    found = {v for k, v in os.environ.items() if SENSITIVE_NAME.search(k) and _may_be_secret(v)}
    for file in files:
        if not file.is_file():
            continue
        try:
            text = file.read_text("utf-8")
            if file.suffix == ".toml":
                found |= _collect(tomli.loads(text))
            else:
                found |= _collect(read_env(text))
        except (OSError, ValueError) as error:
            # The message of the error could quote the line with the key.
            logger.warning(f"Cannot read {file.name} ({type(error).__name__}): keys in it are masked by their form only")
    return found


def _may_be_secret(value: str) -> bool:
    """A path or a switch behind such a name is not worth hiding everywhere."""
    return len(value) >= 8 and not value.isdigit() and not os.path.exists(value)


def _collect(value: Any, secret: bool = False) -> set[str]:
    if isinstance(value, dict):
        parts = [_collect(inner, secret or bool(SENSITIVE_NAME.search(k))) for k, inner in value.items()]
        return set().union(*parts)
    if isinstance(value, list):
        return set().union(*(_collect(inner, secret) for inner in value))
    return {value} if secret and isinstance(value, str) and len(value) >= 8 else set()


def read_env(text: str) -> dict[str, str]:
    found = {}
    for line in text.splitlines():
        name, sign, value = line.strip().removeprefix("export ").partition("=")
        if sign and not name.startswith("#"):
            found[name.strip()] = value.strip().strip("\"'")
    return found


def make_masker(root: Path, extra: Iterable[str] = ()) -> Masker:
    from config.loader import get_system_config_path

    files = [root / ".ai-agent" / "config.toml", root / ".env", get_system_config_path()]
    return Masker({*find_secrets(files), *extra}, Path.home(), getpass.getuser())
