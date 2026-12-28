"""The tasks as datasets in Langfuse. One way: the files in git decide, always.

An item has the same id every time. One that did not change is not sent again, because
each change makes a new version of the dataset.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
from typing import Any

from evals import suite
from evals.monitor.api import DATASETS, ITEMS, Api
from evals.monitor.outbox import Outbox
from evals.monitor.privacy import Admitted, Gate, Refused
from evals.monitor.trial import Link

logger = logging.getLogger(__name__)

MARK = "codingagent evals"  # so that only our own datasets are ever changed
KNOWN = "dataset items"


@dataclass
class Plan:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def make_items(tasks: Path, held_back: Path, version: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The items with the project they belong to, and what is wrong with the others."""
    items, problems = [], []
    for place, hidden in ((tasks, False), (held_back, True)):
        for file in sorted(place.glob("*/task.json")):
            name = suite.hide(file.parent.name) if hidden else file.parent.name
            try:
                items.append(_make_item(file, name, hidden, version))
            except (ValueError, KeyError, OSError) as error:
                # The text of the error could quote a held-back prompt.
                problems.append(f"{name}: its task.json cannot be used ({type(error).__name__})")
    return items, problems


def _make_item(file: Path, name: str, hidden: bool, version: str) -> dict[str, Any]:
    settings = json.loads(file.read_text("utf-8"))
    folder = file.parent
    # A task without a project is one of this project, as everywhere in the suite.
    project = settings.get("project", suite.OWN)
    if hidden:
        content = {
            "input": {"held_back": "The prompt stays on the computer of the evals"},
            "expectedOutput": None,
            "metadata": {"held_back": True, "repository": project},
        }
        dataset = suite.HELDBACK
    else:
        dataset = settings["dataset"]
        fix = folder / "fix.patch"
        known_fix = None
        if fix.exists():
            known_fix = {"path": f"evals/tasks/{name}/fix.patch", "hash": suite.hash_file(fix)}
        content = {
            "input": {"prompt": settings["prompt"], "base": settings["base"]},
            "expectedOutput": {
                "requirements": settings.get("requirements", []),
                "known_fix": known_fix,
            },
            "metadata": {
                "scenario": settings.get("scenario", "none"),
                "repository": project,
                "kind": settings.get("kind", "not stated"),
                "task_hash": _hash_task(folder),
            },
        }
    # Without the version of the suite: it alone is no change of the task.
    fingerprint = suite.hash_value(content)
    content["metadata"] |= {"fingerprint": fingerprint, "suite_version": version, "from": MARK}
    return {
        "id": f"{dataset}.{name}",
        "datasetName": dataset,
        "task": name,
        "project": project,
        "status": "ACTIVE",
        **content,
    }


def _hash_task(folder: Path) -> str:
    files = {
        file.relative_to(folder).as_posix(): suite.hash_file(file)
        for file in sorted(folder.rglob("*"))
        if file.is_file() and "__pycache__" not in file.parts
    }
    return suite.hash_value(files)


def sync(
    api: Api, gate: Gate, outbox: Outbox, items: list[dict[str, Any]], dry_run: bool = False
) -> Plan:
    plan = Plan()
    there = {dataset["name"]: dataset for dataset in api.get_pages(DATASETS)}
    known: dict[str, dict[str, Any]] = {}
    names = sorted({item["datasetName"] for item in items})
    ours = [n for n, d in there.items() if (d.get("metadata") or {}).get("from") == MARK]
    for name in dict.fromkeys([*names, *ours]):
        wanted = {item["id"]: item for item in items if item["datasetName"] == name}
        if name in there and name not in ours:
            plan.problems.append(
                f"The dataset {name} exists in Langfuse but was not made by this program. "
                "It is left alone. Rename it there first"
            )
            continue
        admitted = {}
        for id, item in wanted.items():
            try:
                admitted[id] = gate.item(item["project"], item)
            except Refused as error:
                plan.problems.append(f"{id}: {error}")
        if name not in there and admitted and not dry_run:
            there[name] = api.request(
                "POST", DATASETS, json={"name": name, "metadata": {"from": MARK}}
            )
        old = {}
        if name in there:
            old = {item["id"]: item for item in api.get_pages(ITEMS, datasetName=name)}
        for id, item in admitted.items():
            state = _compare(wanted[id], old.get(id))
            getattr(plan, state).append(id)
            if state != "unchanged" and not dry_run:
                api.send_item(item)
            if name in there:
                known[f"{name}/{wanted[id]['task']}"] = {
                    "dataset_id": there[name]["id"],
                    "item_id": id,
                    "expected": item.entries[0]["expectedOutput"],
                }
        for id, item in old.items():
            if id in wanted or item["status"] == "ARCHIVED":
                continue
            try:
                archived = _make_archived(gate, item)
            except Refused as error:
                plan.problems.append(f"{id} should be archived: {error}")
                continue
            plan.archived.append(id)
            if not dry_run:
                api.send_item(archived)
    if not dry_run:
        outbox.remember(KNOWN, known)
    return plan


def _compare(item: dict[str, Any], old: dict[str, Any] | None) -> str:
    if old is None:
        return "new"
    before = (old.get("metadata") or {}).get("fingerprint")
    same = before == item["metadata"]["fingerprint"] and old["status"] == "ACTIVE"
    return "unchanged" if same else "changed"


def _make_archived(gate: Gate, old: dict[str, Any]) -> Admitted:
    """Everything else stays: what is left out could be emptied."""
    metadata = old.get("metadata") or {}
    item = {name: old.get(name) for name in ("id", "datasetName", "input", "expectedOutput")}
    item |= {"metadata": metadata, "status": "ARCHIVED"}
    return gate.item(metadata.get("repository"), item)


def find_link(outbox: Outbox, dataset: str, task: str) -> Link | None:
    found = (outbox.recall(KNOWN) or {}).get(f"{dataset}/{task}")
    return Link(found["dataset_id"], found["item_id"], found["expected"]) if found else None
