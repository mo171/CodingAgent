"""Brings the labels that the user gave in Langfuse back into a file of this project.

Langfuse shows only the last 30 days on the free plan. So the file is added to, and a
label that is no longer shown there stays in it.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from evals.monitor.api import LABELS, Api

logger = logging.getLogger(__name__)


def fetch_labels(api: Api, trials: dict[str, str]) -> list[dict[str, Any]]:
    """`trials`: the name of the trial for each trace."""
    found, params = [], {"source": "ANNOTATION", "fields": "subject", "limit": 100}
    while True:
        answer = api.request("GET", LABELS, params=params)
        for score in answer["data"]:
            trace = _find_trace(score.get("subject") or {})
            if trace is None:
                logger.warning(f"The label '{score['name']}' belongs to no trace. It is left out")
                continue
            if trace not in trials:
                logger.warning(f"The label '{score['name']}' is about an unknown trace {trace}")
            found.append(
                {
                    "score": score["name"],
                    "value": score["value"],
                    "trial": trials.get(trace, f"trace {trace}"),
                    "time": score["timestamp"],
                }
            )
        cursor = answer["meta"].get("cursor")
        if not cursor:
            return found
        params = params | {"cursor": cursor}


def _find_trace(subject: dict[str, Any]) -> str | None:
    if subject.get("kind") == "trace":
        return subject["id"]
    return subject.get("traceId") if subject.get("kind") == "observation" else None


def _key(label: dict[str, Any]) -> tuple[str, str, str]:
    return label["trial"], label["score"], label["time"]


def merge(file: Path, labels: list[dict[str, Any]]) -> tuple[int, int]:
    """Returns how many are new and how many changed. The order is always the same."""
    lines = file.read_text("utf-8").splitlines() if file.exists() else []
    old = {_key(label): label for label in map(json.loads, filter(str.strip, lines))}
    new = {_key(label): label for label in labels}
    changed = sum(key in old and old[key] != label for key, label in new.items())
    both = old | new
    text = "".join(json.dumps(both[key], ensure_ascii=False) + "\n" for key in sorted(both))
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_name(file.name + ".part")
    part.write_text(text, encoding="utf-8", newline="\n")
    os.replace(part, file)
    return len(set(new) - set(old)), changed
