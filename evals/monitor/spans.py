"""One step of a trial, and how it is written for Langfuse (OpenTelemetry as JSON).

A step cannot be changed after it was sent, so it is sent when it has ended. Its id is
computed from the trial and its position: after a restart it gets the same one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from typing import Any

DEFAULT, WARNING, ERROR = "DEFAULT", "WARNING", "ERROR"
TYPES = {"span", "generation", "agent", "tool", "event"}
FAILED_STATUS = 2  # in OpenTelemetry


@dataclass
class Span:
    id: str
    parent: str | None
    name: str
    type: str
    start: int  # nanoseconds since 1970
    end: int
    input: Any = None
    output: Any = None
    level: str = DEFAULT
    status: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    source: str = ""  # the local place with the full text
    model: str = ""
    parameters: dict[str, Any] | None = None
    usage: dict[str, int] | None = None
    first_piece: str = ""  # ISO time of the first piece of a reply
    tags: list[str] = field(default_factory=list)  # more than those of the trace
    counts: bool = True  # False: a first span that is no result of its experiment


@dataclass
class About:
    """What every span of a trace carries, because it can be filtered only so."""

    trace_id: str
    name: str
    session: str
    environment: str
    root: str  # the id of the first span
    release: str = ""
    version: str = ""
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    experiment: Experiment | None = None


@dataclass
class Experiment:
    """Langfuse takes one trace per task, so each trial number is an experiment."""

    id: str
    name: str
    dataset_id: str  # the id that the server gave
    item_id: str
    metadata: dict[str, Any]  # must be the same in all its traces
    expected: Any = None
    description: str = ""


def make_id(*parts: Any, length: int = 16) -> str:
    text = json.dumps(parts, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def make_trace_id(*parts: Any) -> str:
    return make_id("trace", *parts, length=32)


def get_trace_id(meta: dict[str, Any]) -> str:
    """The trace of a trial, from its meta.json. A trial that was started again is another
    one. Needs neither network nor keys, so that records can hold it as well."""
    return make_trace_id(meta["run"], meta["trial_id"], meta["started"])


def get_root_id(meta: dict[str, Any]) -> str:
    return make_id(meta["run"], meta["trial_id"], meta["started"], "root")


def to_ns(time: datetime) -> int:
    return round(time.timestamp() * 1000) * 1_000_000


def parse_time(text: str) -> int:
    """An ISO time with a time zone. Without one it is refused: it could mean anything."""
    time = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if time.tzinfo is None:
        raise ValueError(f"{text} has no time zone")
    return to_ns(time)


def to_iso(ns: int) -> str:
    time = datetime.fromtimestamp(ns / 1e9, timezone.utc)
    return time.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def to_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _attribute(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, list):
        values = [{"stringValue": str(item)} for item in value]
        return {"key": key, "value": {"arrayValue": {"values": values}}}
    text = value if isinstance(value, str) else to_json(value)
    return {"key": key, "value": {"stringValue": text}}


def to_otlp(about: About, span: Span) -> dict[str, Any]:
    if span.type not in TYPES:
        raise ValueError(f"Unknown type of span: {span.type}")
    found = {
        "langfuse.trace.name": about.name,
        "session.id": about.session,
        "langfuse.environment": about.environment,
        "langfuse.release": about.release,
        "langfuse.version": about.version,
        "langfuse.trace.tags": about.tags + span.tags,
        "langfuse.observation.type": span.type,
        "langfuse.observation.level": span.level,
        "langfuse.observation.status_message": span.status,
        "langfuse.observation.model.name": span.model,
        "langfuse.observation.completion_start_time": span.first_piece,
        "langfuse.observation.model.parameters": span.parameters,
        "langfuse.observation.usage_details": span.usage,
    }
    for key, value in about.metadata.items():
        found[f"langfuse.trace.metadata.{key}"] = value
    for key, value in span.metadata.items():
        found[f"langfuse.observation.metadata.{key}"] = value
    found |= _describe_experiment(about, span)
    # Only these say something by being empty.
    kept = {key: value for key, value in found.items() if value not in (None, "", [], {})}
    for key, value in (("input", span.input), ("output", span.output)):
        if value is not None:
            kept[f"langfuse.observation.{key}"] = to_json(value)
    result = {
        "traceId": about.trace_id,
        "spanId": span.id,
        "name": span.name,
        "kind": 1,
        "startTimeUnixNano": str(span.start),
        "endTimeUnixNano": str(max(span.start, span.end)),
        "attributes": [_attribute(key, value) for key, value in kept.items()],
        "status": {"code": FAILED_STATUS, "message": span.status} if span.level == ERROR else {},
    }
    if span.parent:
        result["parentSpanId"] = span.parent
    return result


def _describe_experiment(about: About, span: Span) -> dict[str, Any]:
    experiment = about.experiment
    if experiment is None or not span.counts:
        return {}
    found = {
        "langfuse.experiment.id": experiment.id,
        "langfuse.experiment.name": experiment.name,
        "langfuse.experiment.dataset.id": experiment.dataset_id,
        "langfuse.experiment.item.id": experiment.item_id,
        "langfuse.experiment.item.root_observation_id": about.root,
    }
    for key, value in experiment.metadata.items():
        found[f"langfuse.experiment.metadata.{key}"] = value
    if span.id == about.root:
        found["langfuse.experiment.description"] = experiment.description
        found["langfuse.experiment.item.expected_output"] = (
            None if experiment.expected is None else to_json(experiment.expected)
        )
    return found


def wrap(spans: list[dict[str, Any]]) -> dict[str, Any]:
    resource = {"attributes": [_attribute("service.name", "codingagent-evals")]}
    scope = {"name": "evals.monitor", "version": "1"}
    return {"resourceSpans": [{"resource": resource, "scopeSpans": [{"scope": scope, "spans": spans}]}]}


def unwrap(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        span
        for resource in body["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]
