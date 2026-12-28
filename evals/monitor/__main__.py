"""The command line. README.md explains it in plain words."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import subprocess
import sys

from evals import suite
from evals.monitor import datasets, labels, scores, units
from evals.monitor.api import Api, ApiError
from evals.monitor.clock import Clock
from evals.monitor.outbox import AlreadyRunning, Outbox
from evals.monitor.privacy import ALLOWED, Gate, make_masker
from evals.monitor.sender import DEFAULT_LIMIT, MONTHLY_BUDGET, Sender
from evals.monitor.sessions import SessionFolder
from evals.monitor.settings import KEY_FILE, ROOT, RUNS, STATE, SettingsError, load_keys
from evals.monitor.watch import Watcher


def read_arguments(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.monitor", description=__doc__)
    jobs = parser.add_mutually_exclusive_group(required=True)
    jobs.add_argument("--watch", action="store_true", help="send what happens, until Ctrl+C")
    jobs.add_argument("--once", action="store_true", help="send what is there now, then stop")
    jobs.add_argument("--send-scores", action="store_true", help="again, after a new judging")
    jobs.add_argument("--retry-refused", action="store_true", help="after the reason was repaired")
    jobs.add_argument("--status", action="store_true", help="what was sent and what waits")
    jobs.add_argument("--estimate", action="store_true", help="units of the runs that are here")
    jobs.add_argument("--plan", nargs=2, type=int, metavar=("TASKS", "TRIALS"), help="units of a plan")
    jobs.add_argument("--check", action="store_true", help="is the key right?")
    jobs.add_argument("--setup", action="store_true", help="create the scores and label lists")
    jobs.add_argument("--sync-datasets", action="store_true", help="tasks in git to datasets")
    jobs.add_argument("--import-labels", type=Path, metavar="FILE", help="labels to a local file")
    parser.add_argument("--run", help="only this run")
    parser.add_argument("--runs-folder", type=Path, default=RUNS)
    parser.add_argument("--state", type=Path, default=STATE, help="where the queue is")
    parser.add_argument(
        "--follow", metavar="TRACES", help="also normal sessions: the trace folder of one project"
    )  # fmt: skip
    parser.add_argument("--project", help="the project of the sessions that are followed")
    parser.add_argument("--old-sessions", action="store_true", help="also those already there")
    parser.add_argument("--unlinked", action="store_true", help="also tasks without a dataset item")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="units per month")
    parser.add_argument("--interval", type=float, default=0.5, help="seconds between two looks")
    parser.add_argument("--dry-run", action="store_true", help="only show what would be done")
    return parser.parse_args(arguments)


def open_sessions(options: argparse.Namespace, outbox: Outbox, clock: Clock) -> SessionFolder | None:
    if options.follow is None:
        if options.project or options.old_sessions:
            raise SettingsError("--project and --old-sessions belong to --follow")
        return None
    if options.project not in ALLOWED:
        raise SettingsError(
            "A trace does not say to which project it belongs. Say it with --project, one of: "
            f"{', '.join(sorted(ALLOWED))}"
        )
    from config.loader import get_data_dir

    folder, shared = Path(options.follow), get_data_dir() / "traces"
    if not folder.is_dir():
        raise SettingsError(f"There is no folder {folder}")
    if folder.resolve() == shared.resolve():
        raise SettingsError(
            f"{folder} holds the sessions of ALL your projects. A private one would be sent as "
            f"{options.project}. Give the project a folder of its own: write\n"
            '  data_dir = ".ai-agent/data"\n'
            "at the top of its .ai-agent/config.toml, and follow .ai-agent/data/traces there"
        )
    known = outbox.recall(f"followed {folder}") or []
    return SessionFolder(folder, options.project, clock, known, options.old_sessions)


def warn_about_key_file() -> int:
    if not KEY_FILE.exists():
        return 0
    asked = subprocess.run(["git", "check-ignore", "-q", str(KEY_FILE)], cwd=ROOT, check=False)
    if asked.returncode == 0:
        return 0
    print(f"ATTENTION: git does not ignore {KEY_FILE}. Add this line to .gitignore:")
    print(".env")
    return 1


def work(options: argparse.Namespace) -> int:
    clock = Clock()
    if options.estimate or options.plan:
        return estimate(options, clock)
    if options.status:
        return show_status(options, clock)
    keys = load_keys()
    api = Api(keys, clock)
    try:
        if options.check:
            project = api.project()
            print(f"The key is right. Project: {project['name']}. Region: {keys.region}")
            return warn_about_key_file()
        outbox = Outbox(options.state, clock)
        try:
            outbox.lock()
            gate = Gate(make_masker(ROOT, (keys.public, keys.secret)))
            return work_with(options, api, outbox, gate, clock)
        finally:
            outbox.close()
    finally:
        api.close()


def work_with(
    options: argparse.Namespace, api: Api, outbox: Outbox, gate: Gate, clock: Clock
) -> int:
    if options.setup:
        return set_up(options, api, outbox)
    if options.sync_datasets:
        return sync_datasets(options, api, outbox, gate)
    if options.import_labels:
        found = labels.fetch_labels(api, outbox.trials())
        new, changed = labels.merge(options.import_labels, found)
        print(f"{len(found)} labels in Langfuse: {new} new and {changed} changed in the file")
        return 0
    sender = Sender(outbox, api, clock, options.limit)
    sessions = open_sessions(options, outbox, clock)
    watcher = Watcher(
        options.runs_folder, gate, outbox, sender, clock, options.run, options.unlinked, sessions
    )
    if options.watch:
        print("Watching. Ctrl+C stops this, and only this: trials go on.", flush=True)
        try:
            watcher.run(options.interval)
        except KeyboardInterrupt:
            print(f"\nStopped. {watcher.describe()}. What waits is sent at the next start")
        return 0
    if options.retry_refused:
        print(f"{outbox.wait_again()} refused entries are tried again")
    if options.send_scores:
        watcher.send_scores_again()
    done = watcher.run_once()
    print(watcher.describe())
    if not done:
        print(f"Not everything was sent. {outbox.last_problem()}")
    return 0 if done else 1


def set_up(options: argparse.Namespace, api: Api, outbox: Outbox) -> int:
    result = scores.set_up(api, dry_run=options.dry_run)
    print(f"{'Would create' if options.dry_run else 'Created'}: {', '.join(result.created) or 'nothing'}")
    print(f"Already right: {len(result.unchanged)}")
    if not options.dry_run:
        outbox.remember(scores.CONFIG_IDS, result.ids)
    for conflict in result.conflicts:
        print(f"CONFLICT, nothing was changed: {conflict}")
    return 1 if result.conflicts else 0


def sync_datasets(options: argparse.Namespace, api: Api, outbox: Outbox, gate: Gate) -> int:
    evals = ROOT / "evals"
    version = "none"
    if (ROOT / suite.LOCK).exists():
        version = str(suite.read(ROOT).version)
    items, problems = datasets.make_items(evals / "tasks", evals / "tasks.heldback", version)
    if not items:
        raise SettingsError(f"There is no usable task. {' '.join(problems)}")
    if problems:
        # A task that cannot be read would look like a removed one, and be archived.
        for problem in problems:
            print(f"PROBLEM: {problem}")
        print("Nothing was sent. Repair these first")
        return 1
    plan = datasets.sync(api, gate, outbox, items, options.dry_run)
    if options.dry_run:
        print("Only a look, nothing is changed:")
    for name in ("new", "changed", "archived"):
        ids = getattr(plan, name)
        print(f"{name}: {len(ids)}{': ' if ids else ''}{', '.join(ids)}")
    print(f"unchanged: {len(plan.unchanged)}")
    for problem in plan.problems:
        print(f"PROBLEM: {problem}")
    return 1 if plan.problems else 0


def _count_used(options: argparse.Namespace, clock: Clock) -> int:
    if not (options.state / "outbox.sqlite").exists():
        return 0
    outbox = Outbox(options.state, clock)
    try:
        return sum(outbox.units(clock.month()).values())
    finally:
        outbox.close()


def estimate(options: argparse.Namespace, clock: Clock) -> int:
    pattern = f"{options.run or '*'}/*/meta.json"
    folders = sorted(file.parent for file in options.runs_folder.glob(pattern))
    found, unusable = units.count_folders(folders)
    if not found:
        print(f"No ended trial in {options.runs_folder}, so there is nothing to count from")
        return 1
    if unusable:
        print(f"{unusable} trials have not ended or cannot be read. They are not counted")
    if options.plan:
        tasks, trials = options.plan
        # A held-back trial sends scores only and would make the others look small.
        open_ones = [u for u in found.values() if u.traces]
        if not open_ones:
            print("Only held-back trials are here, so there is nothing to count from")
            return 1
        total = units.estimate_plan(tasks, trials, open_ones)
        print(f"{tasks} tasks x {trials} trials: about {total} units, from {len(open_ones)} trials here")
    else:
        together = sum(found.values(), units.Units())
        total = together.total
        print(f"{len(found)} trials: {together}")
    print(units.compare(total, _count_used(options, clock)))
    return 0


def show_status(options: argparse.Namespace, clock: Clock) -> int:
    if not (options.state / "outbox.sqlite").exists():
        print("Nothing was sent from here yet")
        return 0
    outbox = Outbox(options.state, clock)
    try:
        for kind, states in outbox.state().items():
            shown = ", ".join(f"{count} {state}" for state, count in sorted(states.items()))
            print(f"{'steps' if kind == 'spans' else kind}: {shown or 'none'}")
        used = outbox.units(clock.month())
        print(f"units in {clock.month()}: {sum(used.values())} of {options.limit}, the plan has {MONTHLY_BUDGET}")
        if problem := outbox.last_problem():
            print(f"last problem: {problem}")
        if outbox.refused_file.exists():
            print(f"what was refused so far, also if it was sent later: {outbox.refused_file}")
    finally:
        outbox.close()
    return 0


def main(arguments: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    # Each request would be a line, with the address.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        return work(read_arguments(arguments))
    except (SettingsError, ApiError, AlreadyRunning, suite.SuiteError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
