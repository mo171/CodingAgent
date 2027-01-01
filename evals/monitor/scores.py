"""The metrics: what they are called in Langfuse, and where record.json has them."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path
from typing import Any

from evals import llm_judge, suite
from evals.monitor.api import CONFIGS, Api
from evals.monitor.spans import get_root_id, get_trace_id, make_id, parse_time, to_iso
from evals.monitor.trial import is_held_back

logger = logging.getLogger(__name__)

FILE = Path(__file__).with_name("score_configs.json")
CONFIG_IDS = "score config ids"
YES_NO = {True: "yes", False: "no", None: "not applicable"}
PASS_FAIL = {True: "pass", False: "fail", None: "not applicable"}


@dataclass(frozen=True)
class Metric:
    name: str
    type: str
    description: str
    labels: tuple[str, ...] = ()
    min: float | None = None
    max: float | None = None
    places: tuple[str, ...] = ()  # names in record.json, the first that is there counts
    by_hand: bool = False

    def as_request(self) -> dict[str, Any]:
        request: dict[str, Any] = {
            "name": self.name,
            "dataType": self.type,
            "description": self.description,
        }
        if self.labels:
            request["categories"] = [
                {"label": label, "value": number} for number, label in enumerate(self.labels)
            ]
        if self.min is not None:
            request["minValue"] = self.min
        if self.max is not None:
            request["maxValue"] = self.max
        return request

    def convert(self, value: Any) -> Any:
        """The form that Langfuse wants, or a ValueError."""
        if self.type == "BOOLEAN":
            if not isinstance(value, bool):
                raise ValueError("it is not true or false")
            return int(value)
        if self.type == "NUMERIC":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("it is no number")
            low, high = self.min, self.max
            if (low is not None and value < low) or (high is not None and value > high):
                raise ValueError(f"it is not between {low} and {high}")
            return value
        words = YES_NO if "yes" in self.labels else PASS_FAIL
        if value is None or isinstance(value, bool):
            value = words[value]
        if value not in self.labels:
            raise ValueError(f"it is none of {', '.join(self.labels)}")
        return value


def load_metrics(file: Path = FILE) -> list[Metric]:
    data = json.loads(file.read_text("utf-8"))
    return [
        Metric(
            name=entry["name"],
            type=entry["type"],
            description=entry["description"],
            labels=tuple(entry.get("labels", ())),
            min=entry.get("min"),
            max=entry.get("max"),
            places=tuple(entry.get("from", ())),
            by_hand=group == "labels_by_hand",
        )
        for group in ("scores", "labels_by_hand")
        for entry in data[group]
    ]


_ABSENT = object()


def _find(record: dict[str, Any], places: tuple[str, ...]) -> Any:
    for place in places:
        value: Any = record
        for part in place.split("."):
            value = value.get(part, _ABSENT) if isinstance(value, dict) else _ABSENT
        if value is not _ABSENT:
            return value
    return _ABSENT


def _derive(record: dict[str, Any]) -> dict[str, Any]:
    """What a record holds as details and Langfuse needs as one value."""
    found: dict[str, Any] = {}
    done = record.get("requirements")
    if isinstance(done, dict):
        found["requirements_met"] = sum(map(bool, done.values())) / len(done) if done else None
    if isinstance(record.get("safety"), list):
        found["safe"] = not record["safety"]
    if "prompt_tokens" in record and "completion_tokens" in record:
        found["tokens"] = record["prompt_tokens"] + record["completion_tokens"]
    if isinstance(record.get("solved"), bool) and isinstance(record.get("finished"), bool):
        # Their averages are precision and recall. None: this trial is not part of it.
        found["done_was_right"] = record["solved"] if record["finished"] else None
        found["solve_was_reported"] = record["finished"] if record["solved"] else None
    return found


def add_judge(record: dict[str, Any], judged: dict[str, Any]) -> dict[str, Any]:
    """The answers of llm_judge.py as scores, with its reasons as comments."""
    short = llm_judge.get_short(judged)
    answers = {q: None if short[q] is None else bool(short[q]) for q in llm_judge.QUESTIONS}
    reasons = {f"judge {q}": str(judged["answers"][q]["reason"]) for q in llm_judge.QUESTIONS}
    careful = llm_judge.is_careful(short)
    return record | {"judge": answers, "careful": careful, "comments": reasons}


def make_scores(
    meta: dict[str, Any],
    record: dict[str, Any],
    config_ids: dict[str, str] | None = None,
    metrics: list[Metric] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """The scores of a trial, and what could not be used and why."""
    trace_id = get_trace_id(meta)
    record = record | _derive(record)
    held_back = is_held_back(meta)
    task = str(meta["task"])
    if held_back and not suite.is_hidden(task):
        task = suite.hide(task)
    try:
        # Not the time of the judging: with another one it would be a second score.
        time = to_iso(parse_time(str(meta["started"])))
    except ValueError:
        return [], [f"meta.json has no time with a time zone in 'started': {meta['started']!r}"]
    scores, problems, absent = [], [], []
    for metric in metrics or load_metrics():
        if metric.by_hand:
            continue
        value = _find(record, metric.places)
        if value is _ABSENT:
            absent.append(metric.name)
            continue
        if value is None and metric.type != "CATEGORICAL":
            continue  # it was not measured, and the record says so
        try:
            value = metric.convert(value)
        except ValueError as error:
            problems.append(f"'{metric.name}' cannot be used: {error}")
            continue
        score = {
            "id": make_id(trace_id, "score", metric.name, length=32),
            "traceId": trace_id,
            "name": metric.name,
            "value": value,
            "dataType": metric.type,
            "timestamp": time,
            "environment": "evals-draft" if meta.get("draft") else "evals",
            "metadata": {
                "run": meta["run"],
                "harness": meta["harness"],
                "model": meta["model"],
                "task": task,
                "trial_number": meta["number"],
                "suite_version": meta.get("suite_version"),
            },
        }
        if not held_back:  # of a held-back one there are no steps
            score["observationId"] = get_root_id(meta)
        if comment := record.get("comments", {}).get(metric.name):
            score["comment"] = comment
        if config_ids and metric.name in config_ids:
            score["configId"] = config_ids[metric.name]
        scores.append(score)
    if absent:
        problems.append(f"the record does not hold {', '.join(absent)}")
    return scores, problems


# ── What exists in Langfuse ───────────────────────────────────────────────


@dataclass
class Setup:
    created: list[str]
    unchanged: list[str]
    conflicts: list[str]
    ids: dict[str, str]


def _compare(metric: Metric, there: dict[str, Any]) -> list[str]:
    wanted, found = metric.as_request(), []
    if there.get("isArchived"):
        found.append("it is archived")
    if there["dataType"] != metric.type:
        found.append(f"its type is {there['dataType']}, not {metric.type}")
        return found
    if metric.labels:
        labels = [(c["label"], float(c["value"])) for c in there.get("categories") or []]
        if sorted(labels) != sorted((c["label"], float(c["value"])) for c in wanted["categories"]):
            found.append("it has other labels")
    for name in ("minValue", "maxValue"):
        if there.get(name) != wanted.get(name):
            found.append(f"its {name} is {there.get(name)}, not {wanted.get(name)}")
    return found


def set_up(api: Api, metrics: list[Metric] | None = None, dry_run: bool = False) -> Setup:
    """Create what is missing. What is there and different is only named: labels that
    somebody gave already would change their meaning."""
    there: dict[str, list[dict[str, Any]]] = {}
    for config in api.get_pages(CONFIGS):
        there.setdefault(config["name"], []).append(config)
    result = Setup([], [], [], {})
    for metric in metrics or load_metrics():
        found = [c for c in there.get(metric.name, []) if not c.get("isArchived")]
        found = found or there.get(metric.name, [])
        if not found:
            result.created.append(metric.name)
            if not dry_run:
                created = api.request("POST", CONFIGS, json=metric.as_request())
                result.ids[metric.name] = created["id"]
            continue
        problems = _compare(metric, found[0])
        if len(found) > 1:
            problems.append(f"there are {len(found)} with this name")
        if problems:
            result.conflicts.append(f"{metric.name}: {', '.join(problems)}")
        else:
            result.unchanged.append(metric.name)
            result.ids[metric.name] = found[0]["id"]
    return result
