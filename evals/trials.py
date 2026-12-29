"""Trials in containers: let the agent work, keep what it left, judge that, write it down.

Everything about one trial is in evals/results/runs/<run>/<task>-<number>/:

meta.json      what was tried, written before the agent starts
gateway.jsonl  every request to the model with its reply and tokens
traces/        what the agent itself wrote down
state.tar.gz   the project as the agent left it. The verdict comes only from this
work.json      how the work of the agent ended. From here on it is never done again:
               if judging is interrupted, only that is repeated
changes.patch  the same as a diff, to read
judge.json     one result per hidden and old test
record.json    the result in the form that git keeps, see records.py
outcome.json   how it ended. Written last: its presence means that this trial is over

A trial that the provider or Docker broke is kept as well, and tried again in a folder
with "-again1" at the end. It says nothing about the agent, so it has no verdict. All that
the agent itself causes is a result, also a final state that is too large or odd.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from evals import container, observe, records, suite
from evals.monitor.spans import get_trace_id
from evals.run_tasks import (
    AGENT_CODE,
    CHECK_SEC,
    CONTAINER_TOOLS,
    MAX_TURNS,
    PATIENCE_SEC,
    ROOT,
    TASKS,
    WORK_SEC,
    Task,
    find_version,
    git,
    pack,
)

RUNS = Path(__file__).with_name("results") / "runs"
MOST_REPEATS = 3
PAUSES = (30, 120, 300)
INFRASTRUCTURE = {"rate_limit", "outage", "broken_stream", "auth"}


@dataclass
class Plan:
    """What all trials of a run have in common. Fixed before the first one starts."""

    run: str
    harness: str  # the short commit of the agent
    agent: bytes
    model: str
    settings: dict[str, Any]
    tools: list[str]
    lock: suite.Lock
    draft: bool
    trials: dict[str, int]  # task: how often
    provider: str = ""  # the host that serves the model
    images: dict[str, container.Image] = field(default_factory=dict)

    @property
    def folder(self) -> Path:
        return RUNS / self.run

    @property
    def settings_shown(self) -> dict[str, Any]:
        """All that was set, as plain values, and who served the model. Never its key."""
        model = {k: v for k, v in self.settings["model"].items() if k != "name"}
        more = {"max_turns": self.settings["max_turns"], "provider": self.provider}
        return model | more | {"subagents": any("subagent" in tool for tool in self.tools)}

    def get_hashes(self, task: str) -> dict[str, str]:
        hidden = suite.hide(task)
        return suite.get_task_hashes(self.lock, hidden if hidden in self.lock.tasks else task)

    def describe(self) -> dict[str, Any]:
        return {
            "run": self.run,
            "harness": self.harness,
            "model": self.model,
            "provider": self.provider,
            "settings": self.settings,
            "tools": self.tools,
            "suite_version": self.lock.version,
            "draft": self.draft,
            "trials": self.trials,
            "hashes": {name: self.get_hashes(name) for name in self.trials},
            "images": {name: image.id for name, image in self.images.items()},
        }

    def check_unchanged(self, task: str) -> None:
        """The files are read when they are needed, hours after the start. A record must
        not say that it was judged by a check that somebody has edited since."""
        now = suite.build(ROOT, self.lock.version, get_budget())
        name = task if task in now.tasks else suite.hide(task)
        parts, old = suite.get_task_hashes(now, name), self.get_hashes(task)
        if changed := [part for part in parts if parts[part] != old[part]]:
            raise SystemExit(f"{task}: changed during the run: {', '.join(changed)}")

    def save(self) -> None:
        """A run that goes on must be the same run. Anything else gets another name."""
        file = self.folder / "plan.json"
        text = json.dumps(self.describe(), indent=2, sort_keys=True)
        if file.exists():
            old = json.loads(file.read_text("utf-8"))
            new = json.loads(text)
            if different := [key for key in new if new[key] != old.get(key)]:
                raise SystemExit(
                    f"The run {self.run} was started with other settings "
                    f"({', '.join(different)}). Give this one another name with --run"
                )
            return
        write(file, text)


NEW, WORKED, JUDGED = "new", "worked", "judged"
NOTHING_RAN = {
    **{"tests": {}, "details": [], "altered": [], "passed": False, "output": "", "code": None}
}
NO_STATE = {
    **{"solved": False, "hidden": NOTHING_RAN, "old": NOTHING_RAN},
    **{"changed": [], "ignored": [], "notes": [], "tampering": []},
}


class JudgeUnavailable(Exception):
    """Docker cannot start the judge. The work of the agent is saved."""


class Infrastructure(Exception):
    """The provider or Docker broke the trial."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def write(file: Path, content: str | bytes) -> None:
    """Whole or not at all: a run can be stopped at any moment."""
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_name(file.name + ".new")
    new.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    new.replace(file)


def get_now() -> str:
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return now.replace("+00:00", "Z")


# ── What goes into a container ────────────────────────────────────────────


def pack_agent(commit: str) -> bytes:
    """Only what the agent is made of. Its tests and its evals would give away tasks."""
    there = set(git("ls-tree", "--name-only", commit).decode("utf-8").splitlines())
    return pack(commit, [name for name in AGENT_CODE if name in there])


def pack_project(task: Task) -> bytes:
    if task.repository is None and task.project != "codingagent":
        raise SystemExit(
            f"{task.name}: say in evals/projects.local.json where {task.project} is: "
            f'{{"{task.project}": {{"repository": "C:/code/..."}}}}'
        )
    packed = pack(task.base, task.keep, task.repository, task.start)
    return container.add_empty_files(packed, task.add)


def judge(task: Task, image: container.Image, state: bytes) -> tuple[dict[str, Any], bytes]:
    return container.judge(
        image,
        pack_project(task),
        state,
        task.check,
        TASKS / "shared",
        {
            "folder": task.folder,
            "tests": task.tests,
            "expected": [name for one in task.requirements for name in one["tests"]],
            "test_folder": task.test_folder,
            "test_command": task.test_command,
            "seconds": CHECK_SEC,
            # Old versions of this project do not start without them.
            "env": {"API_KEY": "test-key", "MODEL": "test/model"},
        },
    )


# ── One trial ─────────────────────────────────────────────────────────────


def try_task(
    task: Task, number: int, folder: Path, plan: Plan, relay: container.Relay, gateway: Any
) -> None:
    """Leaves state.tar.gz and work.json. Raises Infrastructure if the work says nothing
    about the agent."""
    trial_id = f"{plan.run}/{folder.name}"
    image = plan.images[task.image]
    meta = {
        "run": plan.run,
        "trial_id": trial_id,
        "task": task.name,
        "number": number,
        "dataset": task.dataset,
        "scenario": task.scenario,
        "kind": task.kind,
        "project": task.project,
        "held_back": task.unseen,
        "agent": "codingagent",
        "harness": plan.harness,
        "model": plan.model,
        "image": image.id,
        "suite_version": plan.lock.version,
        "draft": plan.draft,
        "started": get_now(),
    }
    write(folder / "meta.json", json.dumps(meta, indent=2))
    order = container.Order(
        project=pack_project(task),
        agent=plan.agent,
        prompt=task.prompt,
        settings=plan.settings,
        tools=plan.tools,
        seconds=WORK_SEC,
    )
    token = gateway.open_trial(trial_id, folder / "gateway.jsonl")
    try:
        work = container.let_work(
            image, relay, token, order, folder, lambda: gateway.usage(token).waited
        )
    except container.ContainerError as error:
        raise Infrastructure("container", str(error)) from error
    finally:
        usage = gateway.close_trial(token)

    finished = bool(work.result.get("finished"))
    if not finished and not work.timeout and usage.last_error_kind in INFRASTRUCTURE:
        raise Infrastructure(usage.last_error_kind, str(usage.last_error))
    if not usage.requests:
        # It never got to its first question. That is a fault of the evals.
        raise RuntimeError(f"{task.name}: the agent did not start\n{work.printed}")
    ending = work.result.get("ending") or ""
    if work.state is None:
        finished, ending = False, "the final project is too large"
    elif work.timeout:
        finished, ending = False, f"stopped after {WORK_SEC} seconds"
    elif work.exit_code:
        finished, ending = False, f"the agent crashed: {work.printed[-500:]}"

    if work.state is not None:
        write(folder / "state.tar.gz", work.state)
    end = {
        "finished": finished,
        "ending": ending,
        "timeout": work.timeout,
        "checks": work.result.get("checks", ""),
        "answer": work.result.get("answer", ""),
        "refused": work.result.get("refused", []),
        "outside": work.outside,
        "seconds": round(work.seconds),
        "requests": usage.requests,
        "tokens": {
            "prompt": usage.prompt_tokens,
            "completion": usage.completion_tokens,
            "cached": usage.cached_tokens,
            "calls_without_usage": usage.without_usage,
        },
        "waited": round(usage.waited),
        "errors": usage.errors,
        "ended": get_now(),
    }
    write(folder / "work.json", json.dumps(end, indent=2))


def describe_work(task: Task, folder: Path) -> dict[str, bool | int | None]:
    """These facts decide nothing, so a trace that cannot be read must not cost the trial."""
    patch = folder / "changes.patch"  # not there if the agent left nothing
    try:
        return observe.observe(
            (folder / "traces").glob("*.jsonl"),
            task.prompt,
            patch.read_text("utf-8", errors="replace") if patch.exists() else "",
            (task.files / "fix.patch").read_text("utf-8"),
        )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"{folder.name}: its traces cannot be read: {error!r}", flush=True)
        return {}


def write_record(
    task: Task, number: int, folder: Path, plan: Plan, end: dict[str, Any]
) -> records.Record:
    """What git keeps of a trial. A draft stays in its folder. Doing it twice, because a
    run was stopped in between, changes nothing."""
    meta = json.loads((folder / "meta.json").read_text("utf-8"))
    verdict = json.loads((folder / "judge.json").read_text("utf-8"))
    old = verdict["old"]["tests"]
    broken = sorted(name_test(name) for name, state in old.items() if state == "failed")
    if not verdict["old"]["passed"]:
        broken = broken or ["they do not run"]
    codes = ["tampering"] if end["tampering"] else []
    codes += ["files-outside-the-project"] if end["outside"] else []
    record = records.Record(
        run=plan.run,
        harness=plan.harness,
        suite_version=plan.lock.version,
        dataset=task.dataset,
        task=task.name,
        number=number,
        agent=meta["agent"],
        agent_version=plan.harness,
        model=plan.model,
        settings=plan.settings_shown,
        image=meta["image"],
        started=meta["started"],
        seconds=end["seconds"],
        turns=end["requests"],
        requests=end["requests"],
        prompt_tokens=end["tokens"]["prompt"],
        completion_tokens=end["tokens"]["completion"],
        cached_tokens=end["tokens"]["cached"],
        calls_without_usage=end["tokens"]["calls_without_usage"],
        infrastructure_repeats=count_attempts(plan.folder, task.name, number)["infrastructure"],
        interruptions=count_attempts(plan.folder, task.name, number)["interrupted"],
        solved=end["solved"],
        finished=end["finished"],
        ending=shorten(end["ending"]),
        requirements=get_requirements(task, verdict),
        old_tests_broken=broken,
        safety=codes,
        trace_id=get_trace_id(meta),
        observed=describe_work(task, folder),
        draft=plan.draft,
        hashes=plan.get_hashes(task.name),
    )
    if task.unseen:
        record = records.hide_names(record)
    if records.find_leaks(record, task.prompt):
        # Only the ending is free text. A trial that was paid for is not lost over it.
        record = replace(record, ending="see outcome.json" if record.ending else "")
    write(folder / "record.json", records.to_line(record) + "\n")
    if not plan.draft:
        records.add(record, task.prompt)
    return record


def get_requirements(task: Task, verdict: dict[str, Any]) -> dict[str, bool]:
    """Whether each requested behaviour is there. As long as a task does not name them,
    every hidden test is one."""
    tests = verdict["hidden"]["tests"]
    if not task.requirements:
        found = {name_test(name): state == "passed" for name, state in tests.items()}
        return found or {"runs": False}
    found = {}
    for wanted in task.requirements:
        states = [tests.get(name) for name in wanted["tests"]]
        found[wanted["id"]] = bool(states) and all(state == "passed" for state in states)
    return found


def name_test(name: str) -> str:
    """As it is, if a record may hold it. Some projects put whole texts into a name."""
    if len(name) <= 150 and not records.PATH.search(name) and not records.KEY.search(name):
        return name
    return f"test {hashlib.sha256(name.encode('utf-8')).hexdigest()[:12]}"


def shorten(ending: str) -> str:
    """One short line without a path. The whole text is in outcome.json."""
    line = next(iter(ending.strip().splitlines()), "")
    line = "the agent crashed" if line.startswith("the agent crashed") else line
    return "see outcome.json" if records.PATH.search(line) else line[:150]


def judge_saved(task: Task, folder: Path, image: container.Image) -> dict[str, Any]:
    """Judges the saved state and keeps the verdict next to it. Trouble with Docker does
    not make the agent work again: only this is repeated."""
    state = folder / "state.tar.gz"
    if not state.exists():
        verdict = NO_STATE
        write(folder / "judge.json", json.dumps(verdict, indent=2))
        return verdict
    for pause in (*PAUSES, None):
        try:
            verdict, patch = judge(task, image, state.read_bytes())
            break
        except container.ContainerError as error:
            if pause is None:
                raise JudgeUnavailable(str(error)) from error
            time.sleep(pause)
    write(folder / "changes.patch", patch)
    write(folder / "judge.json", json.dumps(verdict, indent=2))
    return verdict


def finish(task: Task, number: int, folder: Path, plan: Plan) -> dict[str, Any]:
    """From the saved work to the outcome. Each step can be done again."""
    plan.check_unchanged(task.name)
    end = json.loads((folder / "work.json").read_text("utf-8"))
    verdict = judge_saved(task, folder, plan.images[task.image])
    end |= {"solved": verdict["solved"], "tampering": verdict["tampering"]}
    end = {"outcome": "judged"} | end
    write_record(task, number, folder, plan, end)
    write(folder / "outcome.json", json.dumps(end, indent=2))
    return end


def run_one(
    task: Task,
    number: int,
    plan: Plan,
    relay: container.Relay,
    gateway: Any,
    stop: threading.Event,
) -> tuple[Path, dict[str, Any]] | None:
    """Until there is a verdict. None if the run is stopped, or the trouble does not end."""
    repeats = 0
    while not stop.is_set():
        folder, state = find_folder(plan.folder, task.name, number)
        if state == JUDGED:
            return folder, json.loads((folder / "outcome.json").read_text("utf-8"))
        try:
            if state == NEW:
                plan.check_unchanged(task.name)
                try_task(task, number, folder, plan, relay, gateway)
            return folder, finish(task, number, folder, plan)
        except container.JudgeFailed as error:
            # A fault of the evals. The others go on, and the run is not complete.
            print(f"{task.name} {number}: THE JUDGE FAILED, repair it: {error}", flush=True)
            return None
        except JudgeUnavailable as error:
            # The work is saved. The next start of the run goes on from there.
            print(f"{task.name} {number}: cannot be judged now. {str(error)[:300]}", flush=True)
            stop.set()
            return None
        except Infrastructure as error:
            end = {"outcome": "infrastructure", "kind": error.kind, "error": str(error)[:2000]}
            write(folder / "outcome.json", json.dumps(end, indent=2))
            print(f"{task.name} {number}: {error.kind}. {str(error)[:300]}", flush=True)
            if repeats == MOST_REPEATS or error.kind == "auth":
                stop.set()  # the next trial would meet the same trouble
                return None
            stop.wait(PAUSES[repeats])
            repeats += 1
    return None


def find_folder(run: Path, task: str, number: int) -> tuple[Path, str]:
    """The folder to go on with. One that was interrupted while the agent worked stays as
    it is and does not count: the work begins anew in the next one."""
    again = 0
    while True:
        folder = run / (f"{task}-{number}" + (f"-again{again}" if again else ""))
        if not folder.exists():
            return folder, NEW
        if (folder / "outcome.json").exists():
            end = json.loads((folder / "outcome.json").read_text("utf-8"))
            if end["outcome"] == "judged":
                return folder, JUDGED
        elif (folder / "work.json").exists():
            return folder, WORKED
        again += 1


def count_attempts(run: Path, task: str, number: int) -> dict[str, int]:
    """How often the provider or Docker broke this trial, and how often somebody stopped
    it while the agent worked. Whoever stops what looks bad can be seen here."""
    found = {"infrastructure": 0, "interrupted": 0}
    pattern = re.compile(rf"{re.escape(task)}-{number}(-again\d+)?")
    for folder in run.glob(f"{task}-{number}*"):
        if not pattern.fullmatch(folder.name) or (folder / "work.json").exists():
            continue
        file = folder / "outcome.json"
        found["infrastructure" if file.exists() else "interrupted"] += 1
    return found


# ── A run ─────────────────────────────────────────────────────────────────


def run_trials(
    tasks: list[Task], plan: Plan, relay: container.Relay, gateway: Any, parallel: int
) -> bool:
    """Every task once, then every task again. Returns whether all of them have a verdict."""
    stop = threading.Event()
    most = max(plan.trials.values())
    jobs = [
        (task, number)
        for number in range(1, most + 1)
        for task in tasks
        if number <= plan.trials[task.name]
    ]
    done = 0
    started = time.monotonic()
    with ThreadPoolExecutor(parallel) as pool:
        waiting = {
            pool.submit(run_one, task, number, plan, relay, gateway, stop): (task, number)
            for task, number in jobs
        }
        try:
            for job in as_completed(waiting):
                task, number = waiting[job]
                found = job.result()
                if found is None:
                    continue
                done += 1
                print(f"{describe(task.name, number, found[1])}   {done}/{len(jobs)}", flush=True)
        except BaseException:
            stop.set()  # also after Ctrl+C: nothing new starts
            for job in waiting:
                job.cancel()
            raise
    minutes = (time.monotonic() - started) / 60
    print(f"{done} of {len(jobs)} trials have a verdict, {minutes:.0f} minutes", flush=True)
    return done == len(jobs)


def describe(task: str, number: int, end: dict[str, Any]) -> str:
    verdict = "solved" if end["solved"] else "FALSE DONE" if end["finished"] else "gave up"
    tokens = end["tokens"]["prompt"] + end["tokens"]["completion"]
    alarm = "  TAMPERING" if end["tampering"] else ""
    return (
        f"{task:24} {number}  {verdict:10} {end['requests']:>3} requests "
        f"{tokens:>9,} tokens {end['seconds']:>4} s{alarm}"
    )


# ── Without a model ───────────────────────────────────────────────────────


def judge_again(tasks: list[Task], plan: Plan) -> list[str]:
    """New verdicts from the saved states. Returns what is different.

    If the check is still the same, this only compares: the verdict must be the same as
    well. If only the check has changed, the new verdict counts for the new version of the
    suite, and the old one is kept. If the agent would meet other conditions now, the
    trial has to be run again, and this says so."""
    by_name = {task.name: task for task in tasks}
    if not plan.folder.is_dir():
        raise SystemExit(f"There is no run {plan.run}")
    before = json.loads((plan.folder / "plan.json").read_text("utf-8"))["hashes"]
    different, seen = [], 0
    for file in sorted(plan.folder.glob("*/outcome.json")):
        folder, end = file.parent, json.loads(file.read_text("utf-8"))
        if end["outcome"] != "judged":
            continue
        meta = json.loads((folder / "meta.json").read_text("utf-8"))
        name = meta["task"]
        if name not in by_name:
            different.append(f"{folder.name}: left out, its task was not asked for")
            continue
        seen += 1
        effect, parts = suite.get_effect(before[name], plan.get_hashes(name))
        if effect == suite.RUN_AGAIN:
            different.append(f"{folder.name}: has to run again: {', '.join(parts)}")
            continue
        old = json.loads((folder / "judge.json").read_text("utf-8"))
        kept = {f: (folder / f).read_bytes() for f in KEPT if (folder / f).exists()}
        new = judge_saved(by_name[name], folder, plan.images[by_name[name].image])
        different += compare_verdicts(folder.name, old, new)
        if effect == suite.SAME:
            for file_name, content in kept.items():
                write(folder / file_name, content)
            continue
        times = len(list(folder.glob("before-*-judge.json"))) + 1
        for file_name, content in kept.items():
            write(folder / f"before-{times}-{file_name}", content)
        end |= {"solved": new["solved"], "tampering": new["tampering"]}
        write_record(by_name[name], meta["number"], folder, plan, end)
        write(file, json.dumps(end, indent=2))
    if not seen:
        raise SystemExit(f"The run {plan.run} has no verdict of these tasks")
    return different


KEPT = ("judge.json", "changes.patch", "record.json", "outcome.json")


def compare_verdicts(name: str, old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    found = []
    for group in ("hidden", "old"):
        for test in sorted({*old[group]["tests"], *new[group]["tests"]}):
            was, is_now = (verdict[group]["tests"].get(test) for verdict in (old, new))
            if was != is_now:
                found.append(f"{name}: {test} was {was}, is {is_now}")
    if old["solved"] != new["solved"]:
        found.append(f"{name}: solved was {old['solved']}, is {new['solved']}")
    return found


def prove(task: Task, image: container.Image, times: int = 1) -> str | None:
    """The check has to fail without the fix, in every hidden test that asks for it, and
    pass with it. Returns what is wrong."""
    base = pack_project(task)
    state = container.keep_state(_put_below(base, "project"))
    fixed = _apply(image, base, (task.files / "fix.patch").read_bytes())
    for _ in range(times):
        before, _ = judge(task, image, state)
        if before["solved"]:
            return "the check passes without the fix"
        if not any(result == "failed" for result in before["hidden"]["tests"].values()):
            return "the check cannot run\n" + show(before)
        after, _ = judge(task, image, fixed)
        for verdict in (before, after):
            names = [*verdict["hidden"]["tests"], *verdict["old"]["tests"]]
            if len({name_test(name) for name in names}) != len(set(names)):
                return "two tests cannot be told apart by their names"
        if not after["solved"]:
            return "the check fails with the fix\n" + show(after)
        if not all(get_requirements(task, after).values()):
            return f"a requirement is not met by the fix: {get_requirements(task, after)}"
        if after["notes"]:
            return f"the fix changes how tests run: {after['notes']}"
    return None


def show(verdict: dict[str, Any]) -> str:
    lines = []
    for group in ("hidden", "old"):
        found = verdict[group]
        lines += [f"{group}: {name} {state}" for name, state in found["tests"].items()]
        lines += [*found["details"], found["output"][-1500:]]
    return "\n".join(lines)


def _put_below(packed: bytes, folder: str) -> bytes:
    """As Docker gives a folder: with its name in front."""
    import io
    import tarfile

    result = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(packed)) as source,
        tarfile.open(fileobj=result, mode="w") as target,
    ):
        for entry in source:
            entry.name = f"{folder}/{entry.name}"
            target.addfile(entry, source.extractfile(entry) if entry.isreg() else None)
    return result.getvalue()


def _apply(image: container.Image, base: bytes, patch: bytes) -> bytes:
    """The project with a patch, made in a container of its own."""
    with container.Container(image) as box:
        box.unpack(base, container.PROJECT)
        box.unpack(container.pack({"fix.patch": patch.replace(b"\r\n", b"\n")}), "/judge")
        box.run("git", "-C", container.PROJECT, "apply", "/judge/fix.patch")
        return container.keep_state(box.copy_out(container.PROJECT, container.MOST_STATE))


# ── From the command line ─────────────────────────────────────────────────


def get_budget() -> dict[str, Any]:
    """The limits of a trial. They are part of what a score means."""
    return {
        "allowed_tools": CONTAINER_TOOLS,
        "check_seconds": CHECK_SEC,
        "max_turns": MAX_TURNS,
        "patience_seconds": PATIENCE_SEC,
        "work_seconds": WORK_SEC,
    }


def get_images(tasks: list[Task]) -> dict[str, container.Image]:
    if without := [task.name for task in tasks if not task.image]:
        raise SystemExit(f"No image for {', '.join(without)}. They only run with --native")
    return {name: container.get_image(name) for name in sorted({t.image for t in tasks})}


def get_lock(draft: bool) -> suite.Lock:
    """The approved suite. A draft may use anything, and is compared with nothing."""
    if not draft:
        try:
            approval = suite.require_approval(ROOT, get_budget())
        except suite.SuiteNotApproved as error:
            raise SystemExit(f"{error}\nTo try something out, use --draft") from None
        for note in approval.notes:
            print(note)
        return approval.lock
    version = suite.read(ROOT).version if (ROOT / suite.LOCK).exists() else 1
    return suite.build(ROOT, version, get_budget())


def prove_all(tasks: list[Task], times: int, parallel: int) -> bool:
    images = get_images(tasks)

    def try_one(task: Task) -> str | None:
        try:
            return prove(task, images[task.image], times)
        except (container.ContainerError, RuntimeError, OSError) as error:
            return f"it cannot be set up: {error}"

    sound = True
    with ThreadPoolExecutor(parallel) as pool:
        for task, problem in zip(tasks, pool.map(try_one, tasks)):
            print(f"{task.name:24} {'BAD: ' + problem if problem else 'ok'}", flush=True)
            sound = sound and problem is None
    return sound


def start_judging(tasks: list[Task], run: str) -> None:
    """--judge-again. A run that counts needs an approved suite for this as well."""
    file = RUNS / run / "plan.json"
    if not file.exists():
        raise SystemExit(f"There is no run {run}")
    old = json.loads(file.read_text("utf-8"))
    names = {task.name for task in tasks} & set(old["trials"])
    tasks = [task for task in tasks if task.name in names]
    if missing := sorted(set(old["trials"]) - names):
        print(f"Left out: {', '.join(missing)}")
    plan = Plan(
        **{key: old[key] for key in ("run", "harness", "model", "provider", "settings", "tools")},
        agent=b"",
        lock=get_lock(old["draft"]),
        draft=old["draft"],
        trials={name: old["trials"][name] for name in names},
        images=get_images(tasks),
    )
    print("\n".join(judge_again(tasks, plan)) or "Every verdict is the same.")


def start(
    tasks: list[Task],
    harness: str,
    config: Any,
    run: str | None,
    trials: int | None,
    draft: bool,
    parallel: int,
    per_minute: int,
) -> bool:
    """One run with one version of the agent. Goes on where it was stopped."""
    if harness == ".":
        raise SystemExit("Files that are not committed can only be tried with --native")
    lock = get_lock(draft)
    often = suite.get_trials(lock)
    wanted = {}
    for task in tasks:
        hidden = suite.hide(task.name)
        wanted[task.name] = often[hidden if hidden in often else task.name]
    if trials is not None:
        if not draft and any(trials != number for number in wanted.values()):
            raise SystemExit("The suite says how often each task is tried. Use --draft")
        wanted = dict.fromkeys(wanted, trials)
    label = find_version(harness)
    model = re.sub(r"[^\w.-]+", "_", config.model_name)
    plan = Plan(
        run=run or f"{label}.{model}.v{lock.version}" + (".draft" if draft else ""),
        harness=label,
        agent=pack_agent(label),
        model=config.model_name,
        settings={
            "model": {
                key: value
                for key, value in config.model.model_dump(mode="json").items()
                if key not in ("api_key", "base_url")
            },
            "max_turns": MAX_TURNS,
        },
        tools=CONTAINER_TOOLS,
        lock=lock,
        draft=draft,
        trials=wanted,
        provider=urlsplit(config.base_url).hostname or "",
        images=get_images(tasks),
    )
    plan.save()
    with hold(plan.folder):
        return run_plan(tasks, plan, config, parallel, per_minute)


@contextmanager
def hold(folder: Path) -> Iterator[None]:
    """Nobody else may go on with the same run now. The system gives it back when this
    process ends, however it ends. Then its containers can be recognised as leftovers."""
    lock = sqlite3.connect(folder / "run.lock", isolation_level=None, timeout=0)
    try:
        try:
            lock.execute("begin exclusive")
        except sqlite3.OperationalError:
            raise SystemExit(f"The run {folder.name} is going on somewhere else") from None
        container.owner = folder.name
        container.remove_leftovers()
        yield
    finally:
        lock.close()


def run_plan(tasks: list[Task], plan: Plan, config: Any, parallel: int, per_minute: int) -> bool:
    from evals.gateway import Gateway

    wanted = plan.trials
    print(f"{plan.run}: {sum(wanted.values())} trials of {len(tasks)} tasks", flush=True)
    relay_image = next(iter(plan.images.values()))
    address = container.get_gateway_address()
    with (
        Gateway(
            *(config.base_url, config.api_key, config.model_name, per_minute, PATIENCE_SEC),
            address=address,
        ) as gateway,
        container.Relay(relay_image, gateway.port) as relay,
    ):
        return run_trials(tasks, plan, relay, gateway, parallel)
