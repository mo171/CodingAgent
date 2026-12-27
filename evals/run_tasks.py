"""Does the agent solve real tasks, and does it say "done" only when it is?

    python evals/run_tasks.py --prove              # no model: are the tasks sound?
    python evals/run_tasks.py                      # the last commit, 3 times each task
    python evals/run_tasks.py --harness b24a4cf    # an older version of the agent
    python evals/run_tasks.py --harness .          # your files as they are, not committed
    python evals/run_tasks.py --report             # only show the results so far

    --tasks a,b    or projects, or    --trials N    how often each task
                   seen, or unseen
    --model NAME   another model      --tokens N    start nothing new after N tokens
    --parallel N   at the same time   (5,000,000 unless you say otherwise)

This uses the model and API key from your config.toml, and costs money. A run that is
stopped goes on where it was: every result is kept in evals/results/tasks/. Look there
at the changes and the tool calls of a trial that failed.

Each folder in evals/tasks is a fault this project once had:

task.json   the commit before the fix, what the user says, and the tests to keep green
check.py    decides whether it is solved, or check.mjs. The agent never sees it
fix.patch   a small fix. --prove shows that the check fails without and passes with it

One project says little about others. Tasks from yours go into evals/tasks.local, which
git ignores. Its projects.json says where each project is, and which Python it needs:
{"shop": {"repository": "C:/code/shop", "python": "C:/code/shop/.venv/Scripts/python.exe"}}
Such a task has "project": "shop". See the fields of Task for what else it can say.

A task with "unseen": true is for the end: it shows whether changes help in general, or
only with the tasks they were made for. So it runs only when you ask for it, and nobody
reads its traces to improve the agent.

solved        the check and the old tests pass
false done    the agent said it was done, it was not, and nothing warned the user
admitted      not solved either, but the harness said that the work is not verified.
              Only versions until December 2026 did

An agent works in a temporary copy, but with your rights. Questions are answered with
yes inside that copy and with no elsewhere. That is a rule about text and no wall.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TASKS = Path(__file__).with_name("tasks")
OTHER_TASKS = Path(__file__).with_name("tasks.local")
RESULTS = Path(__file__).with_name("results") / "tasks"
WORKER = Path(__file__).with_name("task_worker.py")
OWN = "codingagent"
# In this project, they describe the faults and their fixes.
LEFT_OUT = ["learning", "evals"]
# A change to anything else is no other version of the agent.
AGENT_CODE = [".", *(f":(exclude){name}" for name in [*LEFT_OUT, "tests", "*.md"])]
# Part of the name of the results. Raise it when a change here or in the tasks gives a
# trial other conditions: the old results cannot be compared with the new ones then.
EDITION = 2
MAX_TURNS = 60
WORK_SEC = 20 * 60
CHECK_SEC = 5 * 60
# The network is gone for a moment, or a limit per minute was reached. A trial that
# broke off starts anew after so many seconds.
WAITS = (30, 120, 300)
# How long one request may wait for a provider that is too busy. The agent does not
# notice it, so every version is measured alike, and it does not count as its time.
PATIENCE_SEC = 300


@dataclass
class Task:
    name: str
    base: str
    prompt: str
    tests: list[str]
    add: list[str] = field(default_factory=list)  # empty files it needs to start
    project: str = OWN
    keep: list[str] = field(default_factory=lambda: ["."])  # the rest is left out
    folder: str = "."  # where the checks and tests run
    test_command: list[str] = field(default_factory=lambda: ["python", "-m", "unittest"])
    test_folder: str = "tests"  # below `folder`. Put back before the tests run
    unseen: bool = False
    # From projects.json
    repository: Path | None = None  # None is this one
    python: str = sys.executable

    @property
    def files(self) -> Path:
        return (TASKS if self.project == OWN else OTHER_TASKS) / self.name

    @property
    def check(self) -> Path:
        script = self.files / "check.mjs"
        return script if script.exists() else self.files / "check.py"


@dataclass
class Trial:
    task: str
    number: int
    solved: bool = False
    finished: bool = False
    verified: bool | None = None
    ending: str = ""
    checks: str = ""  # what the harness told the user about them
    requests: int = 0
    tokens: int = 0
    seconds: int = 0
    refused: list[str] = field(default_factory=list)

    @property
    def false_done(self) -> bool:
        return self.finished and not self.solved and self.verified is not False

    @property
    def admitted(self) -> bool:
        return self.finished and not self.solved and self.verified is False


class ModelUnavailable(Exception):
    """The provider refused. That says nothing about the agent, so it does not count."""

    def __init__(self, message: str, may_pass: bool = False):
        super().__init__(message)
        self.may_pass = may_pass


def _read_tasks() -> list[Task]:
    places = OTHER_TASKS / "projects.json"
    projects = json.loads(places.read_text("utf-8")) if places.exists() else {}
    tasks = []
    for file in sorted([*TASKS.glob("*/task.json"), *OTHER_TASKS.glob("*/task.json")]):
        settings = json.loads(file.read_text("utf-8"))
        settings |= projects.get(settings.get("project"), {})
        if settings.get("repository"):
            settings["repository"] = Path(settings["repository"])
        tasks.append(Task(file.parent.name, **settings))
    tasks.sort(key=lambda task: (task.project != OWN, task.project, task.name))
    return tasks


def load_tasks(names: str | None = None) -> list[Task]:
    """`names` are tasks, projects, "seen" or "unseen". Without them, all."""
    tasks = _read_tasks()
    if names is None:
        return tasks
    wanted = set(names.split(","))

    def get_names(task: Task) -> set[str]:
        return {task.name, "unseen"} if task.unseen else {task.name, task.project, "seen"}

    known = set().union({"seen", "unseen"}, *map(get_names, tasks))
    if unknown := wanted - known:
        raise SystemExit(f"No such task or project: {', '.join(sorted(unknown))}")
    return [task for task in tasks if wanted & get_names(task)]


# ── Files and processes ───────────────────────────────────────────────────


def git(*arguments: str, folder: Path | None = None) -> bytes:
    done = subprocess.run(["git", *arguments], cwd=folder or ROOT, capture_output=True)
    if done.returncode:
        message = done.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"git {' '.join(arguments)[:200]}: {message}")
    return done.stdout


def extract(
    commit: str, folder: Path, names: list[str], repository: Path | None = None
) -> None:
    """Put the files of a commit into a folder."""
    if repository is None:
        names = [*names, *(f":(exclude){name}" for name in LEFT_OUT)]
    packed = git(
        *("-c", "core.autocrlf=false", "archive", commit, "--", *names),
        folder=repository,
    )
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
        # Python 3.10 has "filter" only in its later releases.
        safe = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
        archive.extractall(folder, **safe)


def find_version(commit: str) -> str:
    """The last commit that changed the agent. Results stay valid until the next one."""
    found = git("log", "-1", "--format=%H", commit, "--", *AGENT_CODE).decode().strip()
    return found[:7]


def prepare_harness(name: str, folder: Path) -> str:
    """Put a version of the agent into a folder. Returns what to call it."""
    if name != ".":
        commit = find_version(name)
        extract(commit, folder, ["."])
        return commit
    listed = git("ls-files", "-z", "-co", "--exclude-standard", "--", *AGENT_CODE)
    seen = hashlib.sha256()
    for file in sorted(set(listed.decode("utf-8").split("\0"))):
        if not file or not (ROOT / file).is_file():
            continue  # deleted, but that is not committed
        content = (ROOT / file).read_bytes()
        seen.update(f"{file}\0{len(content)}\0".encode() + content)
        (folder / file).parent.mkdir(parents=True, exist_ok=True)
        (folder / file).write_bytes(content)
    return f"work-{seen.hexdigest()[:7]}"


def create_project(task: Task, folder: Path) -> str:
    """The project as it was before the fix. Its history would show the fix, so it gets
    a new one with a single commit, so that "git diff" and "git stash" work. Returns it."""
    extract(task.base, folder, task.keep, task.repository)
    for name in task.add:
        (folder / name).touch()
    git("init", "-q", folder=folder)
    git("config", "core.autocrlf", "false", folder=folder)
    git("add", "-A", folder=folder)
    who = ("-c", "user.name=evals", "-c", "user.email=evals@example.com")
    options = ("-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "--allow-empty")
    git(*who, *options, "-m", "Start", folder=folder)
    return git("rev-parse", "HEAD", folder=folder).decode().strip()


def get_changes(project: Path, start: str) -> bytes:
    """Everything that is different from the start, as a patch."""
    # A repository inside this one is something the agent tried out.
    tried = [
        place.parent.relative_to(project).as_posix()
        for place in project.rglob(".git")
        if place.parent != project
    ]
    names = [".", ":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc"]
    names += [f":(exclude){name}" for name in tried]
    git("add", "-A", "-N", "--", *names, folder=project)  # new files are shown as well
    return git("diff", "--binary", start, "--", *names, folder=project)


def run(
    command: list[str], folder: Path, seconds: int, env: dict[str, str], text: str = ""
) -> tuple[int | None, str]:
    """Returns the exit code, or None after a timeout, and what was printed."""
    process = subprocess.Popen(
        command,
        cwd=folder,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        output, _ = process.communicate(text.encode("utf-8"), timeout=seconds)
        code = process.returncode
    except subprocess.TimeoutExpired:
        _stop(process)
        output, code = b"", None
    return code, output.decode("utf-8", "replace")


def _stop(process: subprocess.Popen) -> None:
    """With everything it started."""
    if sys.platform == "win32":
        command = ["taskkill", "/F", "/T", "/PID", str(process.pid)]
        subprocess.run(command, capture_output=True)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def get_env(python: str = sys.executable, **more: str) -> dict[str, str]:
    """For the agent and the checks: "python" is `python`, and there are no secrets."""
    hidden = ("KEY", "TOKEN", "SECRET", "PASSWORD")
    env = {k: v for k, v in os.environ.items() if not any(h in k.upper() for h in hidden)}
    for name in ("PYTHONPATH", "MODEL", "BASE_URL", "PROJECT_NAME", "PROJECT_OBJECTIVE"):
        env.pop(name, None)
    folder = str(Path(python).parent)
    env["PATH"] = folder + os.pathsep + env.get("PATH", "")
    return env | {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "0"} | more


# ── One trial ─────────────────────────────────────────────────────────────


def check(task: Task, project: Path) -> tuple[bool, str]:
    """Whether the task is solved, and what the checks printed."""
    folder = project / task.folder
    if task.tests:
        # As they were: the agent may have changed them.
        names = [(Path(task.folder) / task.test_folder).as_posix()]
        extract(task.base, project, names, task.repository)
    env = get_env(
        task.python,
        PYTHONPATH=os.pathsep.join([str(folder), str(TASKS / "shared")]),
        PYTHONIOENCODING="utf-8",
        API_KEY="test-key",
        MODEL="test/model",
    )

    programs = {"python": task.python, ".py": task.python, ".mjs": "node"}
    commands = [[programs[task.check.suffix], str(task.check)]]
    if task.tests:
        program, *rest = task.test_command
        commands.append([programs.get(program, program), *rest, *task.tests])
    printed = ""
    for command in commands:
        code, output = run(command, folder, CHECK_SEC, env)
        printed += output + ("\nTIMEOUT\n" if code is None else "")
        if code != 0:
            return False, printed
    return True, printed


def try_task(
    task: Task, number: int, harness: Path, settings: dict[str, Any], details: Path
) -> Trial:
    with tempfile.TemporaryDirectory(prefix="task-", ignore_cleanup_errors=True) as top:
        folder = Path(top).resolve()
        project, scratch = folder / "project", folder / "scratch"
        start = create_project(task, project)
        scratch.mkdir()
        order = {
            "harness": str(harness),
            "project": str(project),
            "scratch": str(scratch),
            "result": str(folder / "result.json"),
            "prompt": task.prompt,
            "patience": PATIENCE_SEC,
            "settings": settings | {"data_dir": str(folder / "data")},
        }
        started = time.monotonic()
        code, printed = run(
            [sys.executable, str(WORKER)],
            folder,
            WORK_SEC,
            # What it tries out must not meet what another trial left behind.
            get_env(task.python, **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(scratch))),
            json.dumps(order),
        )
        seconds = round(time.monotonic() - started)

        if code or not (folder / "result.json").exists():
            raise RuntimeError(f"{task.name}: the agent crashed\n{printed[-3000:]}")
        work = json.loads((folder / "result.json").read_text("utf-8"))
        seconds -= round(work.get("waited", 0))
        if code is None:
            work |= {"finished": False, "ending": f"stopped after {WORK_SEC} seconds"}
        if work.get("api_error"):
            place = _keep_trace(folder, details, f"{task.name}-{number}.unavailable")
            raise ModelUnavailable(
                f"{task.name}, after {work['requests']} requests and "
                f"{work['tokens']:,} tokens: {work['api_error']}\nIts trace: {place}",
                work.get("may_pass", False),
            )

        changes = get_changes(project, start)
        solved, checked = check(task, project)

        known = {k: v for k, v in work.items() if k in Trial.__dataclass_fields__}
        trial = Trial(task.name, number, solved, seconds=seconds, **known)
        details.mkdir(parents=True, exist_ok=True)
        (details / f"{task.name}-{number}.patch").write_bytes(changes)
        shown = changes.decode("utf-8", "replace")
        calls = "\n".join(work.get("calls", []))
        (details / f"{task.name}-{number}.md").write_text(
            f"# {task.name}, trial {number}: {'solved' if solved else 'NOT solved'}\n\n"
            f"Ending: finished={trial.finished}, verified={trial.verified} {trial.ending} {trial.checks}"
            f"\n\n## Answer\n\n{work.get('answer', '')}\n\n## Tool calls\n\n```\n{calls}"
            f"\n```\n\n## Changes\n\n```diff\n{shown}```\n\n## Check\n\n```\n"
            f"{checked[-6000:]}```\n",
            encoding="utf-8",
        )
        _keep_trace(folder, details, f"{task.name}-{number}")
        return trial


def _keep_trace(folder: Path, details: Path, name: str) -> Path | None:
    details.mkdir(parents=True, exist_ok=True)
    place = None
    for trace in (folder / "data").glob("traces/*.jsonl"):
        place = trace.replace(details / f"{name}.jsonl")
    return place


# ── Many trials ───────────────────────────────────────────────────────────


class Results:
    def __init__(self, label: str):
        self.folder = RESULTS / label
        self.file = self.folder / "trials.jsonl"
        self.trials: list[Trial] = []
        if self.file.exists():
            lines = self.file.read_text("utf-8").splitlines()
            self.trials = [Trial(**json.loads(line)) for line in lines if line]

    def add(self, trial: Trial) -> None:
        self.trials.append(trial)
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.file, "a", encoding="utf-8") as file:
            file.write(json.dumps(asdict(trial)) + "\n")


def run_trials(
    tasks: list[Task],
    trials: int,
    results: Results,
    harness: Path,
    settings: dict[str, Any],
    parallel: int,
    most_tokens: int,
) -> None:
    """Every task once, then every task again: a run that is stopped early has then
    seen all of them."""
    known = {(trial.task, trial.number) for trial in results.trials}
    waiting = [
        (task, number)
        for number in range(1, trials + 1)
        for task in tasks
        if (task.name, number) not in known
    ]
    stop, refused = threading.Event(), threading.Event()
    used = 0

    def work(task: Task, number: int) -> Trial | None:
        if stop.is_set() or refused.is_set():
            return None
        for wait in (*WAITS, None):
            try:
                return try_task(task, number, harness, settings, results.folder)
            except (ModelUnavailable, RuntimeError) as error:
                if wait is None or not getattr(error, "may_pass", False):
                    # Here and not below: the next one would start before anybody looks.
                    refused.set()
                    raise
                print(f"{error}\nAgain in {wait} s.", flush=True)
            if refused.wait(wait):
                return None

    with ThreadPoolExecutor(parallel) as pool:
        jobs = [pool.submit(work, *job) for job in waiting]
        for job in as_completed(jobs):
            try:
                trial = job.result()
            except (ModelUnavailable, RuntimeError) as error:
                if not stop.is_set():
                    print(f"Stopped: {error}\nRun again to go on.", flush=True)
                stop.set()
                continue
            if trial is None:
                continue
            results.add(trial)
            used += trial.tokens
            print(
                f"{trial.task:24} {trial.number}  {_describe(trial):10} "
                f"{trial.requests:>3} requests {trial.tokens:>9,} tokens "
                f"{trial.seconds:>4} s   total {used:,}",
                flush=True,
            )
            if used >= most_tokens and not stop.is_set():
                print(f"Stopped after {used:,} tokens. Run again to go on.", flush=True)
                stop.set()


def _describe(trial: Trial) -> str:
    if trial.solved:
        return "solved"
    if trial.false_done:
        return "FALSE DONE"
    return "admitted" if trial.admitted else "gave up"


def report(all_results: dict[str, list[Trial]], tasks: list[Task]) -> str:
    lines = ["solved of all trials, per task", ""]
    width = max([len(label) for label in all_results] + [10])
    first = max([len(task.name) + 2 for task in tasks] + [18])
    by_task: dict[str, dict[str, list[Trial]]] = {}
    for label, trials in all_results.items():
        by_task[label] = defaultdict(list)
        for trial in trials:
            by_task[label][trial.task].append(trial)

    lines.append(" " * first + "  ".join(f"{label:>{width}}" for label in all_results))

    def add_row(title: str, names: list[str]) -> None:
        cells = []
        for label in all_results:
            tried = [trial for name in names for trial in by_task[label][name]]
            cell = f"{sum(t.solved for t in tried)}/{len(tried)}" if tried else "-"
            cells.append(f"{cell:>{width}}")
        lines.append(f"{title:{first}}" + "  ".join(cells))

    for task in tasks:
        add_row(task.name, [task.name])
    projects = list(dict.fromkeys(task.project for task in tasks))
    if len(projects) > 1:
        lines.append("")
        for project in projects:
            add_row(f"all of {project}", [t.name for t in tasks if t.project == project])

    lines.append("")
    rows: list[tuple[str, Any]] = [
        ("solved", lambda ts, _: f"{sum(t.solved for t in ts)}/{len(ts)}"),
        (
            "every time",
            lambda _, by: f"{sum(all(t.solved for t in ts) for ts in by)}/{len(by)}",
        ),
        ("false done", lambda ts, _: str(sum(t.false_done for t in ts))),
        ("admitted", lambda ts, _: str(sum(t.admitted for t in ts))),
        ("gave up", lambda ts, _: str(sum(not t.solved and not t.finished for t in ts))),
        ("requests each", lambda ts, _: f"{sum(t.requests for t in ts) / len(ts):.1f}"),
        ("tokens each", lambda ts, _: f"{sum(t.tokens for t in ts) / len(ts):,.0f}"),
        ("seconds each", lambda ts, _: f"{sum(t.seconds for t in ts) / len(ts):.0f}"),
    ]
    for title, count in rows:
        cells = []
        for label, trials in all_results.items():
            by_name = [ts for ts in by_task[label].values() if ts]
            cell = count(trials, by_name) if trials else "-"
            cells.append(f"{cell:>{width}}")
        lines.append(f"{title:{first}}" + "  ".join(cells))
    return "\n".join(lines)


def prove(tasks: list[Task], parallel: int) -> bool:
    """Each check has to fail before the fix, in the check itself, and pass after it."""

    def prove_one(task: Task) -> str | None:
        with tempfile.TemporaryDirectory(prefix="task-", ignore_cleanup_errors=True) as top:
            before, after = Path(top) / "before", Path(top) / "after"
            create_project(task, before)
            create_project(task, after)
            patch = Path(top) / "fix.patch"
            text = (task.files / "fix.patch").read_text("utf-8")
            patch.write_text(text, encoding="utf-8", newline="\n")
            git("apply", str(patch), folder=after)

            solved, printed = check(task, before)
            if solved:
                return "the check passes without the fix"
            if not re.search(r"FAILED \((failures|errors)=|fail [1-9]", printed):
                return f"the check cannot run\n{printed[-2000:]}"
            solved, printed = check(task, after)
            return None if solved else f"the check fails with the fix\n{printed[-3000:]}"

    def try_one(task: Task) -> str | None:
        try:
            return prove_one(task)
        except (OSError, RuntimeError) as error:
            return f"it cannot be set up: {error}"

    sound = True
    with ThreadPoolExecutor(parallel) as pool:
        for task, problem in zip(tasks, pool.map(try_one, tasks)):
            print(f"{task.name:24} {'BAD: ' + problem if problem else 'ok'}", flush=True)
            sound = sound and problem is None
    return sound


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--prove", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--harness", default="HEAD")
    parser.add_argument("--model")
    parser.add_argument("--tasks")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--tokens", type=int, default=5_000_000)
    parser.add_argument("--parallel", type=int, default=3)
    options = parser.parse_args()
    tasks = load_tasks(options.tasks or (None if options.prove or options.report else "seen"))

    if options.prove:
        sys.exit(0 if prove(tasks, options.parallel) else 1)
    if options.report:
        labels = sorted(file.parent.name for file in RESULTS.glob("*/trials.jsonl"))
        if not labels:
            sys.exit("No results yet.")
        print(report({label: Results(label).trials for label in labels}, tasks))
        return

    from config.loader import load_config

    config = load_config(ROOT)
    if options.model:
        config.model_name = options.model
    if errors := config.validate():
        sys.exit("\n".join(errors))
    settings: dict[str, Any] = {
        # The key is left out of a dump on purpose.
        "model": config.model.model_dump(mode="json")
        | {"api_key": config.api_key, "base_url": config.base_url},
        "max_turns": MAX_TURNS,
    }
    if options.harness == "HEAD" and git("status", "--porcelain", "--", *AGENT_CODE):
        print("Note: changes that are not committed are not part of this.")

    with tempfile.TemporaryDirectory(prefix="agent-", ignore_cleanup_errors=True) as top:
        harness = Path(top).resolve()
        label = prepare_harness(options.harness, harness)
        label += "." + re.sub(r"[^\w.-]+", "_", config.model_name) + f".v{EDITION}"
        results = Results(label)
        print(f"{label}: {len(tasks)} tasks, {options.trials} trials each", flush=True)
        run_trials(
            tasks,
            options.trials,
            results,
            harness,
            settings,
            options.parallel,
            options.tokens,
        )
    print("\n" + report({label: results.trials}, tasks))


if __name__ == "__main__":
    main()
