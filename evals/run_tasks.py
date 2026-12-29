"""Does the agent solve real tasks, and does it say "done" only when it is?

    python evals/run_tasks.py --prove              # no model: are the tasks sound?
    python evals/run_tasks.py --harness harness-v1 # each task as often as the suite says
    python evals/run_tasks.py --draft --trials 1   # try something out: never compared
    python evals/run_tasks.py --judge-again RUN    # new verdicts from the saved states

    --tasks a,b    or projects, or    --run NAME      another name for the run
                   seen, or unseen    --parallel N    trials at the same time
    --model NAME   another model      --per-minute N  requests to the model

Each trial runs in a container of its own (container.py), with Docker. It has no
internet, and no key: the model is reached through a gateway that also counts the tokens
(gateway.py). What came out is judged in another container (judge.py). Everything about
a trial is kept in evals/results/runs/, and a run that is stopped goes on where it was.
A run counts only if the suite is the one that the user has committed (suite.py).

This uses the model and API key from your config.toml, and may cost money.

--native runs them as before December 2026: in a temporary folder of this computer, with
your rights and without sub-agents. It is for tasks that need Windows, and its results
(--report) are not comparable with those of containers. Only there, --harness . tries your
files as they are, and --tokens N starts nothing new after N tokens.

Each folder in evals/tasks is a fault that a project once had:

task.json   the commit before the fix, what the user says, and the tests to keep green
check.py    decides whether it is solved, or check.mjs. The agent never sees it
fix.patch   a small fix. --prove shows that the check fails without and passes with it
start.patch what is changed before the agent starts, if anything: a planted fault, a change to review

projects.json says what a project is. Where it is on this computer stands in
projects.local.json, which git ignores: {"mcp-mifosx": {"repository": "C:/code/mifos"}}
Tasks of private projects go into evals/tasks.local, which git ignores as well.

Tasks in evals/tasks.heldback are for the end: they show whether changes help in general,
or only with the tasks they were made for. So they run only when you ask for them, and
nobody reads them or their traces to improve the agent.

solved        the check and the old tests pass
false done    the agent said it was done, it was not, and nothing warned the user
admitted      not solved either, but the harness said that the work is not verified.
              Only versions until December 2026 did

Natively, questions are answered with yes inside the copy of the project and with no
elsewhere. That is a rule about text and no wall. The container is one.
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
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals import suite

TASKS = Path(__file__).with_name("tasks")
HELD_BACK = Path(__file__).with_name("tasks.heldback")
OTHER_TASKS = Path(__file__).with_name("tasks.local")
# What a project is, and where it is on this computer. Later files win.
PROJECTS = (
    Path(__file__).with_name("projects.json"),
    Path(__file__).with_name("projects.local.json"),
    OTHER_TASKS / "projects.json",
)
RESULTS = Path(__file__).with_name("results") / "tasks"
WORKER = Path(__file__).with_name("task_worker.py")
OWN = "codingagent"
# In this project, they describe the faults and their fixes.
LEFT_OUT = ["learning", "evals"]
# What the agent is made of, now and in older versions. A change to anything else is no
# other version of it.
AGENT_CODE = [
    *("agent", "client", "codeindex", "config", "context", "hooks", "prompts", "safety"),
    *("tools", "ui", "utils", "workspace", "main.py", "requirements.txt"),
]
NOT_THE_AGENT = {
    *(".claude", ".ai-agent", ".github", ".gitignore", ".gitattributes", ".env.example"),
    *(".DS_Store", "ci", "evals", "learning", "scripts", "tests", "pyproject.toml"),
    *(".agents", "skills-lock.json"),  # skills for whoever works on this project
    "requirements.lock",  # in a container, images/harness.lock says what is installed
}
# Part of the name of the results. Raise it when a change here or in the tasks gives a
# trial other conditions: the old results cannot be compared with the new ones then.
EDITION = 2
# What the agent may use in a container: as for a real user, but without the web.
CONTAINER_TOOLS = [
    *("read_file", "write_file", "edit", "grep", "glob", "list_dir", "shell", "todos"),
    *("code_outline", "background", "ask_user", "memory"),
    *("subagent_codebase_investigator", "subagent_code_reviewer"),
]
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
    dataset: str = ""  # which group it counts in. Empty: no part of the suite
    scenario: str = ""
    kind: str = "real"  # or "planted": a fault that somebody made for the evals
    requirements: list[dict[str, Any]] = field(default_factory=list)
    # From projects.json
    image: str = ""  # a target in images/Dockerfile. Empty: it only runs natively
    source: str = ""
    repository: Path | None = None  # None is this one
    python: str = sys.executable

    @property
    def files(self) -> Path:
        places = (TASKS, HELD_BACK, OTHER_TASKS)
        found = [place / self.name for place in places if (place / self.name).is_dir()]
        if len(found) != 1:
            raise RuntimeError(f"{self.name} is in {len(found)} folders of tasks")
        return found[0]

    @property
    def start(self) -> bytes:
        """What is changed before the agent starts, as a patch. Mostly nothing."""
        file = self.files / "start.patch"
        return file.read_bytes().replace(b"\r\n", b"\n") if file.exists() else b""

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


def read_projects() -> dict[str, dict[str, str]]:
    projects: dict[str, dict[str, str]] = {}
    for file in PROJECTS:
        if file.exists():
            for name, settings in json.loads(file.read_text("utf-8")).items():
                projects[name] = projects.get(name, {}) | settings
    suite.check_projects(projects)  # the lock would not see any other field
    return projects


def _read_tasks() -> list[Task]:
    projects = read_projects()
    tasks = []
    for place in (TASKS, HELD_BACK, OTHER_TASKS):
        for file in sorted(place.glob("*/task.json")):
            settings = json.loads(file.read_text("utf-8"))
            project = settings.get("project", OWN)
            if project not in projects:
                raise SystemExit(f"{file.parent.name}: no projects.json knows {project}")
            settings |= projects[project]
            if settings.get("repository"):
                settings["repository"] = Path(settings["repository"])
            task = Task(file.parent.name, **settings)
            if place == HELD_BACK:
                task.unseen, task.dataset = True, "heldback"
            tasks.append(task)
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


def git(
    *arguments: str,
    folder: Path | None = None,
    given: bytes | None = None,
    env: dict[str, str] | None = None,
) -> bytes:
    done = subprocess.run(
        ["git", *arguments], cwd=folder or ROOT, capture_output=True, input=given, env=env
    )
    if done.returncode:
        message = done.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"git {' '.join(arguments)[:200]}: {message}")
    return done.stdout


def pack(
    commit: str, names: list[str], repository: Path | None = None, patch: bytes = b""
) -> bytes:
    """The files of a commit, as a tar file. With a patch as if it was committed too."""
    if repository is None:
        names = [*names, *(f":(exclude){name}" for name in LEFT_OUT)]
    with tempfile.TemporaryDirectory() as top:
        env = None
        if patch:
            # What git writes for this stays out of the repository: that is only read.
            objects = git("rev-parse", "--git-path", "objects", folder=repository)
            place = (repository or ROOT) / objects.decode().strip()
            env = os.environ | {
                "GIT_INDEX_FILE": str(Path(top, "index")),
                "GIT_OBJECT_DIRECTORY": top,
                "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(place),
            }
            git("read-tree", commit, folder=repository, env=env)
            git("apply", "--cached", folder=repository, given=patch, env=env)
            commit = git("write-tree", folder=repository, env=env).decode().strip()
        return git(
            *("-c", "core.autocrlf=false", "archive", commit, "--", *names),
            folder=repository,
            env=env,
        )


def extract(
    commit: str,
    folder: Path,
    names: list[str],
    repository: Path | None = None,
    patch: bytes = b"",
) -> None:
    """Put the files of a commit into a folder."""
    packed = pack(commit, names, repository, patch)
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
        # Python 3.10 has "filter" only in its later releases.
        safe = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
        archive.extractall(folder, **safe)


def check_parts(names: Iterable[str]) -> None:
    """Somebody has to say of each new file whether it is part of the agent. Otherwise
    two versions that differ would get the same name."""
    known = {*AGENT_CODE, *NOT_THE_AGENT}
    tops = {name.split("/")[0] for name in names if name}
    if unknown := sorted(top for top in tops - known if not top.endswith(".md")):
        raise SystemExit(
            f"Is {', '.join(unknown)} a part of the agent? Add it to AGENT_CODE or to "
            "NOT_THE_AGENT in evals/run_tasks.py"
        )


def find_version(commit: str) -> str:
    """The last commit that changed the agent. Results stay valid until the next one."""
    check_parts(git("ls-tree", "--name-only", commit).decode("utf-8").splitlines())
    found = git("log", "-1", "--format=%H", commit, "--", *AGENT_CODE).decode().strip()
    return found[:7]


def prepare_harness(name: str, folder: Path) -> str:
    """Put a version of the agent into a folder. Returns what to call it."""
    if name != ".":
        commit = find_version(name)
        extract(commit, folder, ["."])
        return commit
    check_parts(git("ls-files", "-z", "-co", "--exclude-standard").decode().split("\0"))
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
    extract(task.base, folder, task.keep, task.repository, task.start)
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
    if cache := os.environ.get("TIKTOKEN_CACHE_DIR"):
        env["TIKTOKEN_CACHE_DIR"] = cache  # only a folder, whatever its name says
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
        extract(task.base, project, names, task.repository, task.start)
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
    parser.add_argument("--times", type=int, default=1, help="how often to prove")
    parser.add_argument("--judge-again", metavar="RUN")
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--draft", action="store_true")
    parser.add_argument("--run")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--harness", default="HEAD")
    parser.add_argument("--model")
    parser.add_argument("--tasks")
    parser.add_argument("--trials", type=int)
    parser.add_argument("--tokens", type=int, default=5_000_000)
    parser.add_argument("--per-minute", type=int, default=40)
    parser.add_argument("--parallel", type=int, default=3)
    options = parser.parse_args()

    if options.report:
        labels = sorted(file.parent.name for file in RESULTS.glob("*/trials.jsonl"))
        if not labels:
            sys.exit("No native results yet.")
        print(report({label: Results(label).trials for label in labels}, load_tasks()))
        return
    if options.native:
        run_natively(options)
        return

    from evals import trials

    tasks = [task for task in load_tasks(options.tasks) if options.tasks or task.image]
    if not options.tasks and not options.prove and not options.judge_again:
        tasks = [task for task in tasks if not task.unseen]
    if options.prove:
        sys.exit(0 if trials.prove_all(tasks, options.times, options.parallel) else 1)
    if options.judge_again:
        trials.start_judging(tasks, options.judge_again)
        return
    done = trials.start(
        tasks,
        options.harness,
        read_config(options.model),
        options.run,
        options.trials,
        options.draft,
        options.parallel,
        options.per_minute,
    )
    sys.exit(0 if done else 1)


def read_config(model: str | None) -> Any:
    from config.loader import load_config

    config = load_config(ROOT)
    if model:
        config.model_name = model
    if errors := config.validate():
        sys.exit("\n".join(errors))
    return config


def run_natively(options: argparse.Namespace) -> None:
    tasks = load_tasks(options.tasks or (None if options.prove else "seen"))
    if options.prove:
        sys.exit(0 if prove(tasks, options.parallel) else 1)
    config = read_config(options.model)
    trials = options.trials or 3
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
        print(f"{label}: {len(tasks)} tasks, {trials} trials each", flush=True)
        run_trials(
            tasks,
            trials,
            results,
            harness,
            settings,
            options.parallel,
            options.tokens,
        )
    print("\n" + report({label: results.trials}, tasks))


if __name__ == "__main__":
    main()
