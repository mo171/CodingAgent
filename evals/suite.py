"""Which tasks and rules gave a score, and did the user approve them?

    python -m evals.suite --check                  # may the suite be used as it is?
    python -m evals.suite --check --base main      # the same, against a commit, for CI
    python -m evals.suite --write --version 2      # a new lock, for the user to commit
    python -m evals.suite --diff main              # what is different, and what to repeat

evals/suite.lock holds a version and a hash of everything that decides a score. It is
approved when the user has committed it. Two scores may be compared only where these
hashes are equal. So nobody has to remember to raise a number.

A task in evals/tasks.heldback stays unknown: its name is written as a hash, and no
message says what is in it. On a computer without it, it is reported and not checked.
"""

from __future__ import annotations

import argparse
import ast
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, fields, replace
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOCK = "evals/suite.lock"
CHANGELOG = "evals/CHANGELOG.md"
HELDBACK = "heldback"
OWN = "codingagent"  # tasks without a "project" come from here
# How often each task is tried.
TRIALS = {
    "core": 3,
    "subagents": 3,
    "approach": 3,
    "behaviour": 3,
    HELDBACK: 3,
    "windows": 3,
    "regression": 1,
}
BUDGET = {"allowed_tools", "check_seconds", "max_turns", "patience_seconds", "work_seconds"}
NOTHING = "none"
# The code that makes the conditions of a trial.
RUNNER = ("container.py", "gateway.py", "relay.py", "task_worker.py", "trials.py")
# In run_tasks.py, only these do. The rest is the command line and the native trials.
RUN_TASKS = "run_tasks.py"
DEFINITIONS = (
    *("LEFT_OUT", "AGENT_CODE", "CONTAINER_TOOLS", "Task", "pack", "check_parts"),
    *("read_projects", "_read_tasks"),
)
RUNNER_PARTS = (*RUNNER, *(f"{RUN_TASKS}: {name}" for name in DEFINITIONS))
# What projects.json may say. Only the image decides a score, and it is hashed.
PROJECT_FIELDS = {"image", "source", "repository", "python"}

SAME = "same"
JUDGE_AGAIN = "judge again"  # the saved final states are still good
RUN_AGAIN = "run again"
# Everything that is hashed: what to call it, and what a change of it asks for.
TASK_PARTS = {
    "prompt": ("the prompt", RUN_AGAIN),
    "settings": ("the settings in task.json", RUN_AGAIN),
    "image": ("the image of its project", RUN_AGAIN),
    "extra": ("the extra files", RUN_AGAIN),
    "check": ("the hidden check", JUDGE_AGAIN),
    "requirements": ("the requirements", JUDGE_AGAIN),
    "fix": ("the reference fix", SAME),  # only --prove uses it
}
SUITE_PARTS = {
    "budget": ("the budget", RUN_AGAIN),
    "images": ("the images", RUN_AGAIN),
    "runner": ("the code that runs a trial", RUN_AGAIN),
    "judge": ("judge.py", JUDGE_AGAIN),
    "rubrics": ("the rubrics", JUDGE_AGAIN),
    "shared": ("the shared check helpers", JUDGE_AGAIN),
}


class SuiteError(Exception):
    """The suite cannot be read, or breaks a rule."""


class SuiteNotApproved(SuiteError):
    def __init__(self, problems: list[str]):
        super().__init__("The suite is not approved:\n" + "\n".join(f"- {p}" for p in problems))
        self.problems = problems


@dataclass(frozen=True)
class Lock:
    version: int
    budget: dict[str, Any]
    datasets: dict[str, dict[str, Any]]  # name: {"trials": 3, "tasks": [...]}
    images: dict[str, str]  # file: hash
    judge: str
    rubrics: dict[str, str]
    runner: dict[str, str]
    shared: dict[str, str]
    tasks: dict[str, dict[str, str]]  # task: {part: hash}


@dataclass(frozen=True)
class Approval:
    lock: Lock
    notes: list[str]  # what could not be checked here


# ── Hashes ────────────────────────────────────────────────────────────────


def _short(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:16]


def hash_file(file: Path) -> str:
    """Git may give a text file other line ends on Windows. That is no change."""
    content = file.read_bytes()
    if b"\0" not in content[:8000]:  # how git finds out what is a text
        content = content.replace(b"\r\n", b"\n")
    return _short(content)


def _parse(file: Path) -> ast.Module:
    try:
        return ast.parse(file.read_bytes())
    except (OSError, SyntaxError, ValueError) as error:
        raise SuiteError(f"evals/{file.name} cannot be read: {type(error).__name__}") from None


def hash_code(file: Path) -> str:
    """What the code does: comments, docstrings and the way it is written do not count."""
    return hash_value(_simplify(_parse(file)))


def _find_names(statement: ast.stmt) -> set[str]:
    """What a statement at the top of a file defines or changes."""
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    if isinstance(statement, kinds):
        return {statement.name}
    names = set()
    for node in ast.walk(statement):
        if isinstance(node, kinds):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
    return names


def hash_definitions(file: Path, names: Iterable[str]) -> dict[str, str]:
    tree = _parse(file)
    hashes, missing = {}, []
    for name in names:
        found = [statement for statement in tree.body if name in _find_names(statement)]
        if not found:
            missing.append(name)
        hashes[f"{file.name}: {name}"] = hash_value(_simplify(found))
    if missing:
        raise SuiteError(f"evals/{file.name} does not define {', '.join(missing)}")
    return hashes


def _hash_runner(evals: Path) -> tuple[dict[str, str], list[str]]:
    """The hashes, and what is wrong."""
    hashes, problems = {}, []
    for name in RUNNER:
        try:
            hashes[name] = hash_code(evals / name)
        except SuiteError as error:
            problems.append(str(error))
    try:
        hashes |= hash_definitions(evals / RUN_TASKS, DEFINITIONS)
    except SuiteError as error:
        problems.append(str(error))
    return hashes, problems


def _simplify(node: Any) -> Any:
    """Like ast.dump, which gives other texts in other versions of Python."""
    if isinstance(node, list):
        return [_simplify(item) for item in node]
    if not isinstance(node, ast.AST):
        return ascii(node)
    documented = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    found = {}
    for name, value in ast.iter_fields(node):
        first = 0
        if isinstance(node, documented) and name == "body" and ast.get_docstring(node, False):
            first = 1
        # Newer versions have more fields, which are empty for code that does not use them.
        if value is not None and value != []:
            found[name] = _simplify(value[first:] if first else value)
    if isinstance(node, ast.Constant):
        found.pop("kind", None)  # u"" is the same as ""
    return [type(node).__name__, found]


def hash_value(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return _short(text.encode("utf-8"))


def hide(name: str) -> str:
    """What a held-back task is called in every file that others can see."""
    return f"{HELDBACK}-{hashlib.sha256(name.encode('utf-8')).hexdigest()[:12]}"


def is_hidden(name: str) -> bool:
    return bool(re.fullmatch(rf"{HELDBACK}-[0-9a-f]{{12}}", name))


def _load_json(text: str) -> Any:
    def refuse_doubles(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found = dict(pairs)
        if len(found) != len(pairs):
            raise ValueError("a field is there twice")
        return found

    return json.loads(text, object_pairs_hook=refuse_doubles)


def _list_files(folder: Path) -> dict[str, Path]:
    return {
        file.relative_to(folder).as_posix(): file
        for file in folder.rglob("*")
        if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc"
    }


def _hash_files(folder: Path) -> dict[str, str]:
    return {name: hash_file(file) for name, file in sorted(_list_files(folder).items())}


def check_projects(projects: dict[str, dict[str, Any]]) -> None:
    """A project may not bring settings of its tasks: nobody would see them change."""
    unknown = {name for settings in projects.values() for name in settings} - PROJECT_FIELDS
    if unknown:
        raise SuiteError(
            f"a project may not say {', '.join(sorted(unknown))}. That belongs in task.json"
        )


def _read_images(evals: Path) -> dict[str, str]:
    """Which image each project runs in. The files of this computer come last and win, as
    in run_tasks.py. They also hold private paths, which stay out of everything here."""
    images: dict[str, str] = {}
    for name in ("projects.json", "projects.local.json", "tasks.local/projects.json"):
        if not (evals / name).exists():
            continue
        try:
            projects = _load_json((evals / name).read_text("utf-8"))
            check_projects(projects)
        except SuiteError as error:
            raise SuiteError(f"evals/{name}: {error}") from None
        except (ValueError, AttributeError, TypeError):
            raise SuiteError(f"evals/{name} is not valid") from None
        for project, settings in projects.items():
            # As in run_tasks.py: an empty image wins as well.
            images[project] = settings.get("image", images.get(project, ""))
    return images


def _hash_task(folder: Path, images: dict[str, str]) -> tuple[dict[str, str], str | None]:
    """The hash of each part, and the dataset it says it is in."""
    files = _list_files(folder)
    for needed in ("task.json", "fix.patch"):
        if needed not in files:
            raise SuiteError(f"it has no {needed}")
    checks = [name for name in ("check.py", "check.mjs") if name in files]
    if len(checks) != 1:
        raise SuiteError("it needs either check.py or check.mjs")
    try:
        settings = _load_json(files.pop("task.json").read_text("utf-8"))
        prompt = settings.pop("prompt")
        requirements = settings.pop("requirements", [])
        dataset = settings.get("dataset")
        image = images.get(settings.get("project", OWN))
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise SuiteError(f"its task.json is not valid ({type(error).__name__})") from None
    check, fix = files.pop(checks[0]), files.pop("fix.patch")
    extra = {name: hash_file(file) for name, file in files.items()}
    parts = {
        "prompt": hash_value(prompt),
        "settings": hash_value(settings),
        "image": hash_value(image) if image else NOTHING,
        "extra": hash_value(extra) if extra else NOTHING,
        "check": hash_value([checks[0], hash_file(check)]),
        "requirements": hash_value(requirements) if requirements else NOTHING,
        "fix": hash_file(fix),
    }
    return parts, dataset


def build(
    repository: Path,
    version: int,
    budget: dict[str, Any],
    trials: dict[str, int] = TRIALS,
) -> Lock:
    """The lock that fits the files as they are now."""
    if set(budget) != BUDGET:
        different = ", ".join(sorted(set(budget) ^ BUDGET))
        raise SuiteError(f"The budget has missing or unknown fields: {different}")
    evals = repository / "evals"
    images = _read_images(evals)
    tasks: dict[str, dict[str, str]] = {}
    datasets: dict[str, dict[str, Any]] = {}
    problems = []
    for place in ("tasks", "tasks.heldback"):
        held_back = place != "tasks"
        for folder in sorted((evals / place).glob("*")):
            # Git leaves the folder of a removed task when Python has cached something.
            if not folder.is_dir() or folder.name in ("shared", "__pycache__"):
                continue
            if not _list_files(folder):
                continue
            name = hide(folder.name) if held_back else folder.name
            try:
                parts, dataset = _hash_task(folder, images)
                if held_back:
                    dataset = dataset or HELDBACK
                if (dataset == HELDBACK) != held_back:
                    raise SuiteError("held-back tasks, and only they, belong in tasks.heldback")
                if dataset not in trials:
                    raise SuiteError(
                        "its dataset is unknown" if dataset else 'it has no "dataset"'
                    )
            except SuiteError as error:
                problems.append(f"{name}: {error}")
                continue
            tasks[name] = parts
            entry = datasets.setdefault(dataset, {"trials": trials[dataset], "tasks": []})
            entry["tasks"].append(name)
    runner, wrong = _hash_runner(evals)
    problems += wrong
    if problems:
        raise SuiteError("\n".join(problems))
    judge = evals / "judge.py"
    rubrics = _hash_files(evals / "rubrics")
    return _normal(
        Lock(
            version=version,
            budget=budget | {"allowed_tools": sorted(set(budget["allowed_tools"]))},
            datasets=datasets,
            images=_hash_files(evals / "images"),
            judge=hash_file(judge) if judge.exists() else NOTHING,
            rubrics={name: value for name, value in rubrics.items() if name.endswith(".md")},
            runner=runner,
            shared=_hash_files(evals / "tasks" / "shared"),
            tasks=tasks,
        )
    )


def _normal(lock: Lock) -> Lock:
    datasets = {
        name: {"trials": entry["trials"], "tasks": sorted(entry["tasks"])}
        for name, entry in lock.datasets.items()
    }
    return replace(lock, datasets=datasets)


def read_groups(repository: Path) -> dict[str, dict[str, str]]:
    """What each task belongs to, to look at results in groups."""
    groups = {}
    for file in sorted((repository / "evals" / "tasks").glob("*/task.json")):
        settings = _load_json(file.read_text("utf-8"))
        groups[file.parent.name] = {
            "project": settings.get("project", OWN),
            "scenario": settings.get("scenario", NOTHING),
            "kind": settings.get("kind", "real"),
        }
    for file in sorted((repository / "evals" / "tasks.heldback").glob("*/task.json")):
        groups[hide(file.parent.name)] = {"project": HELDBACK, "scenario": HELDBACK}
    return groups


# ── The file ──────────────────────────────────────────────────────────────


def to_text(lock: Lock) -> str:
    return json.dumps(asdict(lock), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def from_text(text: str, place: str = LOCK) -> Lock:
    def need(condition: bool, message: str) -> None:
        if not condition:
            raise SuiteError(f"{place}: {message}")

    try:
        data = _load_json(text)
    except ValueError as error:
        raise SuiteError(f"{place} is no valid JSON: {error}") from None
    need(isinstance(data, dict), "it is not an object")
    if different := set(data) ^ {field.name for field in fields(Lock)}:
        raise SuiteError(f"{place}: missing or unknown: {', '.join(sorted(different))}")
    version = data["version"]
    need(type(version) is int and version > 0, "the version is not a whole number above 0")
    for name in ("budget", "datasets", "images", "rubrics", "runner", "shared", "tasks"):
        need(isinstance(data[name], dict), f"{name} is not an object")
    need(set(data["budget"]) == BUDGET, "the budget has missing or unknown fields")
    need(set(data["runner"]) == set(RUNNER_PARTS), "the runner has missing or unknown files")
    for name, parts in data["tasks"].items():
        fits = isinstance(parts, dict) and set(parts) == set(TASK_PARTS)
        need(fits, f"{name} has missing or unknown parts")
    members = []
    for name, entry in data["datasets"].items():
        fits = isinstance(entry, dict) and set(entry) == {"tasks", "trials"}
        need(fits, f"the dataset {name} needs tasks and trials")
        need(type(entry["trials"]) is int and entry["trials"] > 0, f"{name}: wrong trials")
        names = entry["tasks"]
        fits = isinstance(names, list) and all(isinstance(task, str) for task in names)
        need(fits, f"the tasks of {name} are not a list of names")
        members += names
        hidden = all(is_hidden(task) == (name == HELDBACK) for task in names)
        need(hidden, f"{name}: the names of held-back tasks, and only they, are hashes")
    need(sorted(members) == sorted(data["tasks"]), "each task belongs in one dataset")
    hashes = [data["judge"]]
    for group in (
        *(data["images"], data["rubrics"], data["runner"], data["shared"]),
        *data["tasks"].values(),
    ):
        hashes += group.values()
    for value in hashes:
        shape = rf"[0-9a-f]{{16}}|{NOTHING}"
        need(isinstance(value, str) and bool(re.fullmatch(shape, value)), f"{value!r} is no hash")
    return _normal(Lock(**data))


def read(repository: Path) -> Lock:
    file = repository / LOCK
    if not file.exists():
        raise SuiteError(f"{LOCK} does not exist")
    return from_text(file.read_text("utf-8"))


def write(repository: Path, lock: Lock) -> None:
    (repository / LOCK).write_text(to_text(lock), encoding="utf-8", newline="\n")


# ── What is different ─────────────────────────────────────────────────────


def _compare_files(title: str, old: dict[str, str], new: dict[str, str]) -> list[str]:
    lines = []
    for name in sorted(set(old) | set(new)):
        if name not in old:
            lines.append(f"{title}: {name} is new")
        elif name not in new:
            lines.append(f"{title}: {name} is gone")
        elif old[name] != new[name]:
            lines.append(f"{title}: {name} changed")
    return lines


def _compare_budgets(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    lines = []
    for name in sorted(BUDGET):
        before, after = old[name], new[name]
        if before == after:
            continue
        if name == "allowed_tools":
            signs = [f"+{tool}" for tool in after if tool not in before]
            signs += [f"-{tool}" for tool in before if tool not in after]
            lines.append(f"budget: {name} changed: {' '.join(signs)}")
        else:
            lines.append(f"budget: {name} was {before}, is {after}")
    return lines


def _compare_datasets(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    lines = []
    for name in sorted(set(old) | set(new)):
        before, after = old.get(name), new.get(name)
        if before is None or after is None:
            lines.append(f"dataset {name}: it is {'new' if before is None else 'gone'}")
        elif before["trials"] != after["trials"]:
            lines.append(
                f"dataset {name}: each task was tried {before['trials']} times, "
                f"is tried {after['trials']} times"
            )
    before = {task: name for name, entry in old.items() for task in entry["tasks"]}
    after = {task: name for name, entry in new.items() for task in entry["tasks"]}
    for task in sorted(set(before) & set(after)):
        if before[task] != after[task]:
            lines.append(f"{task}: moved from dataset {before[task]} to {after[task]}")
    return lines


def _compare_tasks(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    lines = []
    for task in sorted(set(old) | set(new)):
        if task not in old:
            lines.append(f"{task}: the task is new")
        elif task not in new:
            lines.append(f"{task}: the task is gone")
        else:
            changed = find_changes(old[task], new[task], TASK_PARTS)
            lines += [f"{task}: {TASK_PARTS[part][0]} changed" for part in changed]
    return lines


COMPARE: dict[str, Callable[[Any, Any], list[str]]] = {
    "version": lambda old, new: [f"suite version: was {old}, is {new}"],
    "budget": _compare_budgets,
    "datasets": _compare_datasets,
    "images": lambda old, new: _compare_files("images", old, new),
    "judge": lambda old, new: ["judge.py changed"],
    "rubrics": lambda old, new: _compare_files("rubrics", old, new),
    "runner": lambda old, new: _compare_files("runner", old, new),
    "shared": lambda old, new: _compare_files("shared check helpers", old, new),
    "tasks": _compare_tasks,
}


def compare(old: Lock, new: Lock) -> list[str]:
    """A sentence for each difference. Empty means that they are the same."""
    lines = []
    for field in fields(Lock):
        before, after = getattr(old, field.name), getattr(new, field.name)
        if before == after:
            continue
        if field.name not in COMPARE:
            raise SuiteError(f"Nobody has said how to compare {field.name}")
        found = COMPARE[field.name](before, after)
        if not found:
            raise SuiteError(f"{field.name} is different, but the difference has no name")
        lines += found
    return lines


def find_changes(old: dict[str, str], new: dict[str, str], known: Iterable[str]) -> list[str]:
    """The names of the hashes that differ. A forgotten one is no equal one."""
    for hashes in (old, new):
        if different := set(hashes) ^ set(known):
            raise SuiteError(f"Hashes are missing or unknown: {', '.join(sorted(different))}")
    return [name for name in known if old[name] != new[name]]


def get_task_hashes(lock: Lock, task: str) -> dict[str, str]:
    """Everything that decides a score of this task. A record keeps it."""
    if task not in lock.tasks:
        raise SuiteError(f"{task} is not in version {lock.version} of the suite")
    return lock.tasks[task] | {part: hash_value(getattr(lock, part)) for part in SUITE_PARTS}


def get_effect(old: dict[str, str], new: dict[str, str]) -> tuple[str, list[str]]:
    """What has to be repeated before two scores of a task may be compared, and why.
    Takes what `get_task_hashes` gives."""
    parts = TASK_PARTS | SUITE_PARTS
    changed = [parts[name] for name in find_changes(old, new, parts)]
    for effect in (RUN_AGAIN, JUDGE_AGAIN):
        if reasons := [title for title, asks in changed if asks == effect]:
            return effect, reasons
    if unknown := [title for title, asks in changed if asks != SAME]:
        raise SuiteError(f"Nobody has said what a change asks for: {', '.join(unknown)}")
    return SAME, []


def get_effects(old: Lock, new: Lock) -> dict[str, str]:
    """For each task of the new lock. A new task has no old score."""
    effects = {}
    for task in new.tasks:
        effects[task] = RUN_AGAIN
        if task in old.tasks:
            hashes = get_task_hashes(old, task), get_task_hashes(new, task)
            effects[task] = get_effect(*hashes)[0]
    return effects


def get_trials(lock: Lock, datasets: Iterable[str] | None = None) -> dict[str, int]:
    """How often each task has to be tried."""
    names = list(lock.datasets if datasets is None else datasets)
    if unknown := set(names) - set(lock.datasets):
        raise SuiteError(f"No such dataset: {', '.join(sorted(unknown))}")
    entries = [lock.datasets[name] for name in names]
    return {task: entry["trials"] for entry in entries for task in entry["tasks"]}


def _find_changed_tasks(old: Lock, new: Lock) -> set[str]:
    def describe(lock: Lock) -> dict[str, Any]:
        times = get_trials(lock)
        homes = {t: name for name, entry in lock.datasets.items() for t in entry["tasks"]}
        return {t: (get_task_hashes(lock, t), times[t], homes[t]) for t in lock.tasks}

    before, after = describe(old), describe(new)
    return {task for task in before.keys() | after if before.get(task) != after.get(task)}


# ── Approval ──────────────────────────────────────────────────────────────


def _git(*arguments: str, folder: Path) -> str:
    from evals.run_tasks import git  # it imports this module

    try:
        return git(*arguments, folder=folder).decode("utf-8")
    except (OSError, RuntimeError) as error:
        raise SuiteError(str(error)) from None


def _read_committed_text(repository: Path, commit: str) -> str | None:
    """The lock in a commit, or None if there is none."""
    if commit.startswith("-"):
        raise SuiteError(f"{commit} is no commit")
    try:
        return _git("cat-file", "blob", f"{commit}:./{LOCK}", folder=repository)
    except SuiteError as failure:
        try:
            _git("rev-parse", "--verify", f"{commit}^{{commit}}", folder=repository)
        except SuiteError as error:
            raise SuiteError(f"There is no commit {commit} here: {error}") from None
        if _git("ls-tree", commit, "--", LOCK, folder=repository):
            raise failure  # it is there, and cannot be read
        return None


def read_committed(repository: Path, commit: str = "HEAD") -> Lock | None:
    text = _read_committed_text(repository, commit)
    return None if text is None else from_text(text, f"{LOCK} in {commit}")


def find_committed(repository: Path, version: int) -> Lock | None:
    """The newest committed lock with this version. None if no commit here has one."""
    commits = _git("log", "--format=%H", "HEAD", "--", LOCK, folder=repository).split()
    for commit in ("HEAD", *commits):
        try:
            lock = read_committed(repository, commit)
        except SuiteError:
            continue  # from a time when a lock looked different
        if lock and lock.version == version:
            return lock
    return None


def read_budget() -> dict[str, Any]:
    from evals.trials import get_budget  # it imports this module

    return get_budget()


def _add_missing(built: Lock, lock: Lock) -> tuple[Lock, list[str]]:
    """Held-back tasks are only on the computer of the user. Elsewhere, the lock is
    believed for them."""
    missing = [task for task in lock.tasks if is_hidden(task) and task not in built.tasks]
    if not missing:
        return built, []
    known = lock.datasets[HELDBACK]
    entry = built.datasets.get(HELDBACK, {"trials": known["trials"], "tasks": []})
    entry = entry | {"tasks": [*entry["tasks"], *missing]}
    built = replace(
        built,
        tasks=built.tasks | {task: lock.tasks[task] for task in missing},
        datasets=built.datasets | {HELDBACK: entry},
    )
    return _normal(built), [f"{task}: not here, not checked" for task in sorted(missing)]


def check_files(
    repository: Path, lock: Lock, budget: dict[str, Any] | None = None
) -> Approval:
    """Raises SuiteNotApproved if the files are not those of the lock."""
    try:
        built = build(repository, lock.version, budget or read_budget())
    except SuiteError as error:
        raise SuiteNotApproved(str(error).splitlines()) from None
    built, notes = _add_missing(built, lock)
    if differences := compare(lock, built):
        raise SuiteNotApproved(differences)
    return Approval(lock, notes)


def _check_committed(repository: Path) -> list[str]:
    committed = _read_committed_text(repository, "HEAD")
    if committed is None:
        return [f"{LOCK} is not committed. The commit of the user is the approval"]
    text = (repository / LOCK).read_bytes().decode("utf-8")
    if text.replace("\r\n", "\n") == committed.replace("\r\n", "\n"):
        return []
    try:
        lines = compare(from_text(committed, f"{LOCK} in HEAD"), read(repository))
    except SuiteError as error:
        lines = [str(error)]
    lines = lines or ["only the way it is written"]
    return [f"{LOCK} is not the committed one: {line}" for line in lines]


def require_approval(repository: Path, budget: dict[str, Any] | None = None) -> Approval:
    """Passes only if the files fit the lock, and the user has committed this lock."""
    problems = []
    try:
        lock = read(repository)
        problems += _check_committed(repository)
    except SuiteError as error:
        raise SuiteNotApproved([str(error)]) from None
    approval = None
    try:
        approval = check_files(repository, lock, budget)
    except SuiteNotApproved as error:
        problems += error.problems
    if problems or approval is None:
        raise SuiteNotApproved(problems)
    return approval


# ── The changelog ─────────────────────────────────────────────────────────

AFFECTED = "Affected tasks"
# Each field, and whether "none" is an answer.
FIELDS = {
    "What changed": False,
    "Why": False,
    "Trace that caused it": True,
    "Expected effect": True,
    AFFECTED: True,
    "Old scores no longer comparable": True,
}
FIELD = re.compile(rf"\s*(?:[-*]\s+)?(?:\*\*)?({'|'.join(FIELDS)}):(?:\*\*)?(.*)")
PLACEHOLDER = re.compile(
    r"(?i:\W*|(to be )?(fill|filled|added|written|done|decided)( (this )?in)?\W*|n/?a|x+"
    r"|placeholder|unknown|<[^>]*>|\[[^\]]*\])\.?|(.*\W)?(TODO|TBD|FIXME|XXX)(\W.*)?"
)


def read_changelog(text: str) -> dict[int, dict[str, str]]:
    """The fields of each entry."""
    entries: dict[int, dict[str, str]] = {}
    entry: dict[str, str] | None = None
    current = None
    for line in re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).splitlines():
        if line.startswith("#"):
            entry = current = None
            if found := re.match(r"##\s+(\d+)(?!\S)", line):
                version = int(found[1])
                if version in entries:
                    raise SuiteError(f"{CHANGELOG} has two entries for version {version}")
                entry = entries[version] = {}
        elif entry is None:
            continue
        elif found := FIELD.fullmatch(line):
            current = found[1]
            if current in entry:
                raise SuiteError(f'{CHANGELOG}: "{current}" is there twice in one entry')
            entry[current] = found[2].strip()
        elif current:
            entry[current] = f"{entry[current]} {line.strip()}".strip()
    return entries


def _get_named_tasks(
    entry: dict[str, str], known: dict[str, set[str]]
) -> tuple[set[str], list[str]]:
    """The tasks it names, and the names that are neither a task nor a dataset."""
    named: set[str] = set()
    unknown = []
    words = re.split(r"[,\s]+", entry.get(AFFECTED, "").strip().rstrip("."))
    for word in (text.strip("`") for text in words):
        if word in known:
            named |= known[word]
        elif word and word != NOTHING:
            unknown.append(word)
    return named, unknown


def check_changelog(repository: Path, lock: Lock | None, base: str = "HEAD") -> list[str]:
    """What is wrong with the version and its entry. `base` is what was approved before.
    `lock` is None if there is no file."""
    file = repository / CHANGELOG
    try:
        entries = read_changelog(file.read_text("utf-8") if file.exists() else "")
        before = read_committed(repository, base)
    except SuiteError as error:
        return [str(error)]
    if lock is None:
        gone = f"{LOCK} was removed: {base} has it, with version {before and before.version}"
        return [gone] if before else [f"{LOCK} does not exist"]
    if lock.version not in entries:
        return [f"{CHANGELOG} has no entry ## {lock.version}"]
    problems = []
    for name, may_be_none in FIELDS.items():
        text = entries[lock.version].get(name, "")
        empty = text.rstrip(".").lower() == NOTHING and not may_be_none
        if empty or PLACEHOLDER.fullmatch(text):
            problems.append(f'{CHANGELOG}, version {lock.version}: "{name}" is not filled')

    old = before or Lock(0, lock.budget, {}, {}, NOTHING, {}, {}, {}, {})
    changes = compare(replace(old, version=lock.version), lock)
    if changes and lock.version <= old.version:
        problems += [
            f"The suite changed, but its version is still {lock.version}: {change}"
            for change in changes
        ]
    elif lock.version < old.version:
        problems.append(f"The version went back from {old.version} to {lock.version}")

    known: dict[str, set[str]] = {"all": {*old.tasks, *lock.tasks}}
    for name, entry in [*old.datasets.items(), *lock.datasets.items()]:
        known[name] = known.get(name, set()) | set(entry["tasks"])
    known |= {task: {task} for task in known["all"]}
    named, unknown = _get_named_tasks(entries[lock.version], known)
    if changes:  # without a change, a task that is gone since then is not known here
        problems += [
            f'{CHANGELOG}: "{AFFECTED}" names {word}, which is no task or dataset'
            for word in unknown
        ]
    for version in range(old.version + 1, lock.version):
        named |= _get_named_tasks(entries.get(version, {}), known)[0]
    for task in sorted(_find_changed_tasks(old, lock) - named):
        problems.append(f'{CHANGELOG}: {task} changed, but "{AFFECTED}" does not name it')
    return problems


# ── The command line ──────────────────────────────────────────────────────


def _check(repository: Path, base: str, budget: dict[str, Any]) -> int:
    problems, notes = [], []
    try:
        notes = require_approval(repository, budget).notes
    except SuiteNotApproved as error:
        problems += error.problems
    try:
        lock = read(repository) if (repository / LOCK).exists() else None
        problems += check_changelog(repository, lock, base)
    except SuiteError as error:
        problems.append(str(error))
    problems = list(dict.fromkeys(problems))
    lines = notes + [f"NOT APPROVED: {problem}" for problem in problems]
    if not problems:
        lines.append(f"Version {read(repository).version} of the suite is approved.")
    print("\n".join(lines))
    return 1 if problems else 0


def _write(repository: Path, version: int | None, budget: dict[str, Any]) -> int:
    committed = read_committed(repository)
    present = read(repository) if (repository / LOCK).exists() else committed
    version = version or (present.version if present else 1)
    lock = build(repository, version, budget)
    notes: list[str] = []
    if present:
        lock, notes = _add_missing(lock, present)
    if committed:
        changes = compare(replace(committed, version=version), lock)
        if version < committed.version or (changes and version == committed.version):
            print(f"Not written: version {committed.version} is approved, and this is another:")
            print("\n".join(f"- {change}" for change in changes))
            print(f"Use --version {committed.version + 1}.")
            return 1
    write(repository, lock)
    print("\n".join([*notes, f"Wrote version {version} to {LOCK}: {len(lock.tasks)} tasks."]))
    for problem in check_changelog(repository, lock):
        print(f"Still to do: {problem}")
    print("It counts when the user has committed it.")
    return 0


def _diff(repository: Path, commit: str, budget: dict[str, Any]) -> int:
    old = read_committed(repository, commit)
    if old is None:
        print(f"{commit} has no {LOCK}, so there is nothing to compare with.")
        return 1
    present = read(repository) if (repository / LOCK).exists() else old
    new, notes = _add_missing(build(repository, present.version, budget), present)
    lines = [*notes, *(compare(old, new) or ["Nothing is different."]), ""]
    effects = get_effects(old, new)
    lines += [f"{task:32} {effect}" for task, effect in sorted(effects.items())]
    print("\n".join(lines))
    return 0


def main(arguments: list[str] | None = None, budget: dict[str, Any] | None = None) -> int:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--check", action="store_true")
    what.add_argument("--write", action="store_true")
    what.add_argument("--diff", metavar="COMMIT")
    parser.add_argument("--base", metavar="COMMIT", help="with --check")
    parser.add_argument("--version", type=int, help="with --write")
    parser.add_argument("--repository", type=Path, default=ROOT)
    options = parser.parse_args(arguments)
    if (options.base and not options.check) or (options.version is not None and not options.write):
        parser.error("--base goes with --check, and --version with --write")
    if options.version is not None and options.version < 1:
        parser.error("a version is a whole number above 0")
    try:
        budget = budget or read_budget()
        if options.check:
            return _check(options.repository, options.base or "HEAD", budget)
        if options.write:
            return _write(options.repository, options.version, budget)
        return _diff(options.repository, options.diff, budget)
    except SuiteError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
