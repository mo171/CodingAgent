"""Looks at the local files again and again, and passes on what has ended.

It only reads the folders of the trials. When it is stopped, or killed, the trials do not
notice, and the next start continues where it was.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

from evals import llm_judge, suite
from evals.monitor.clock import Clock
from evals.monitor.datasets import find_link
from evals.monitor.lines import read_json
from evals.monitor.outbox import WAITING, Outbox
from evals.monitor.privacy import Gate, Refused
from evals.monitor.scores import CONFIG_IDS, add_judge, make_scores
from evals.monitor.sender import Sender
from evals.monitor.sessions import SessionFolder
from evals.monitor.spans import get_trace_id
from evals.monitor.trial import (
    GIVE_UP,
    JUDGED,
    BadMeta,
    Link,
    TrialView,
    check_meta,
    close_abandoned,
    get_place,
    is_held_back,
    make_about,
    read_outcome,
)

logger = logging.getLogger(__name__)


@dataclass
class Trial:
    folder: Path
    meta: dict[str, Any]
    trace_id: str
    held_back: bool
    view: TrialView
    link: Link | None = None


class Watcher:
    def __init__(
        self,
        runs: Path,
        gate: Gate,
        outbox: Outbox,
        sender: Sender | None,
        clock: Clock,
        only_run: str | None = None,
        unlinked: bool = False,
        sessions: SessionFolder | None = None,
        give_up: float = GIVE_UP,
    ):
        self._runs = runs
        self._gate = gate
        self._outbox = outbox
        self._sender = sender
        self._clock = clock
        self._only_run = only_run
        self._unlinked = unlinked
        self._sessions = sessions
        self._give_up = give_up
        self._trials: dict[Path, Trial] = {}
        self._left_out: dict[Path, str] = {}  # with the start of the trial that was refused
        self._ended: dict[Path, str] = {}
        self._newest: dict[str, str] = {}  # the last start of each task and number
        self._said: set[str] = set()

    # ── One round ─────────────────────────────────────────

    def read(self) -> int:
        """Returns how many new entries are in the outbox."""
        added = 0
        # None: it is being written.
        metas = {folder: read_json(folder / "meta.json") for folder in self._find_folders()}
        for meta in filter(None, metas.values()):
            same = _get_repeats(meta)
            self._newest[same] = max(self._newest.get(same, ""), str(meta.get("started")))
        for folder, meta in metas.items():
            trial = self._get_trial(folder, meta) if meta else None
            if trial is None:
                continue
            try:
                added += self._read_trial(trial)
            except Refused as error:
                self._leave_out(folder, trial.meta, str(error))
            except OSError as error:
                self._say(f"{folder.name} cannot be read right now: {error}")
            except Exception as error:
                # One strange trial must not end the monitoring of the others.
                logger.exception(f"{folder.name} cannot be understood")
                self._leave_out(folder, trial.meta, f"{type(error).__name__}, see above")
        return added + self._read_sessions()

    def step(self) -> int:
        added = self.read()
        if self._sender:
            self._sender.step()
        return added

    def run(self, interval: float) -> None:
        while True:
            self.step()
            self._clock.sleep(interval)

    def run_once(self, interval: float = 0.5, patience: float = 120) -> bool:
        """Everything that is there. True if all of it was sent."""
        if self._sender is None:
            raise ValueError("Nothing to send with")
        until = self._clock.now() + patience
        while True:
            self.step()
            waits = sum(self._outbox.waiting(kind) for kind in ("spans", "scores"))
            closing = [t for t in self._trials.values() if t.folder not in self._ended]
            ending = any((t.folder / "outcome.json").exists() for t in closing)
            ending = ending or (self._sessions is not None and self._sessions.is_closing())
            if not waits and not ending:
                return True
            only_held = self._sender.over_limit() and not self._outbox.waiting("scores")
            if only_held or self._clock.now() > until:
                return False
            self._clock.sleep(interval)

    # ── Trials ────────────────────────────────────────────

    def _find_folders(self) -> list[Path]:
        pattern = f"{self._only_run or '*'}/*/meta.json"
        return sorted(file.parent for file in self._runs.glob(pattern))

    def _get_trial(self, folder: Path, meta: dict[str, Any]) -> Trial | None:
        start = str(meta.get("started"))
        if self._left_out.get(folder) == start or self._ended.get(folder) == start:
            return None
        known = self._trials.get(folder)
        if known and known.meta["started"] == meta.get("started"):
            return known
        try:
            check_meta(meta)
            trial = self._open(folder, meta)
        except (BadMeta, Refused) as error:
            self._leave_out(folder, meta, str(error))
            return None
        if trial:
            self._trials[folder] = trial
        return trial

    def _open(self, folder: Path, meta: dict[str, Any]) -> Trial | None:
        trace_id = get_trace_id(meta)
        held_back = is_held_back(meta)
        link = None
        if self._outbox.trace_state(trace_id) == "ended":
            self._ended[folder] = str(meta["started"])
            return None
        if meta["dataset"] and not held_back and not self._unlinked:
            link = find_link(self._outbox, str(meta["dataset"]), str(meta["task"]))
            if link is None:
                self._say(
                    f"{folder.name} waits: its task {meta['task']} of {meta['dataset']} is not known "
                    "in Langfuse, and a trace cannot be linked later. Run --sync-datasets, or "
                    "start with --unlinked to send without the link"
                )
                return None
        # Asked before anything is remembered or sent.
        self._gate.scores(meta["project"], trace_id, [])
        if not held_back:
            self._close_earlier(folder, meta, trace_id)
        self._outbox.open_trace(
            trace_id, _name_trial(meta, held_back), get_place(folder), {} if held_back else meta
        )
        view = TrialView(folder, meta, self._clock, self._give_up)
        return Trial(folder, meta, trace_id, held_back, view, link)

    def _close_earlier(self, folder: Path, meta: dict[str, Any], trace_id: str) -> None:
        """The same folder held another attempt, which nobody can end any more."""
        for id, old in self._outbox.open_traces(get_place(folder)).items():
            if id != trace_id and old:
                about = make_about(old, self._find_old_link(old))
                span = close_abandoned(old)
                self._outbox.put(self._gate.spans(old["project"], False, about, [span]))
                self._outbox.end_trace(id)

    def _find_old_link(self, meta: dict[str, Any]) -> Link | None:
        if self._unlinked or not meta["dataset"]:
            return None
        return find_link(self._outbox, str(meta["dataset"]), str(meta["task"]))

    def _read_trial(self, trial: Trial) -> int:
        meta, added = trial.meta, 0
        outcome = read_outcome(trial.folder)
        over = outcome is not None
        if not trial.held_back:
            trial.view.repeated = self._newest[_get_repeats(meta)] > str(meta["started"])
            spans = trial.view.read()
            over, outcome = trial.view.over, trial.view.outcome
            if spans:
                about = make_about(meta, trial.link)
                added += self._outbox.put(self._gate.spans(meta["project"], False, about, spans))
        if not over:
            return added
        if outcome is None:
            logger.warning(
                f"{get_place(trial.folder)} was closed without an outcome. "
                "If it goes on after all, the rest is not sent"
            )
        elif outcome.get("outcome") == JUDGED:
            added += self._send_record(trial.folder, meta)
        self._outbox.end_trace(trial.trace_id)
        self._ended[trial.folder] = str(meta["started"])
        self._trials.pop(trial.folder, None)
        return added

    def _send_record(self, folder: Path, meta: dict[str, Any]) -> int:
        record = read_json(folder / "record.json")
        if record is None:
            logger.error(f"{get_place(folder)} was judged, but has no record.json. No scores are sent")
            return 0
        # Made later, by evals/llm_judge.py. Then --send-scores sends it.
        if judged := read_json(folder / llm_judge.FILE):
            record = add_judge(record, judged)
        return self.send_scores(meta, record)

    def send_scores(self, meta: dict[str, Any], record: dict[str, Any]) -> int:
        scores, problems = make_scores(meta, record, self._outbox.recall(CONFIG_IDS))
        for problem in problems:
            self._say(f"A score is missing: {problem}")
        if not scores:
            return 0
        return self._outbox.put(self._gate.scores(meta["project"], get_trace_id(meta), scores))

    def send_scores_again(self) -> int:
        """After a run was judged again. Only what is different goes out, and replaces the old."""
        added = 0
        for folder in self._find_folders():
            meta, outcome = read_json(folder / "meta.json"), read_outcome(folder)
            if meta is None or outcome is None or outcome.get("outcome") != JUDGED:
                continue
            try:
                check_meta(meta)
                added += self._send_record(folder, meta)
            except (BadMeta, Refused) as error:
                self._leave_out(folder, meta, str(error))
        return added

    # ── Normal sessions ───────────────────────────────────

    def _read_sessions(self) -> int:
        if self._sessions is None:
            return 0
        added = 0
        for about, spans in self._sessions.read():
            self._outbox.open_trace(about.trace_id, f"session {about.session}", "", {})
            added += self._outbox.put(
                self._gate.spans(self._sessions.project, False, about, spans)
            )
        self._outbox.remember(f"followed {self._sessions.folder}", self._sessions.get_open())
        return added

    # ── Saying it ─────────────────────────────────────────

    def _leave_out(self, folder: Path, meta: dict[str, Any], reason: str) -> None:
        self._left_out[folder] = str(meta.get("started"))
        self._trials.pop(folder, None)
        logger.error(f"NOT SENT: {get_place(folder)}. {reason}")

    def _say(self, message: str) -> None:
        if message not in self._said:
            self._said.add(message)
            logger.warning(message)

    def describe(self) -> str:
        state = self._outbox.state()
        units = self._outbox.units(self._clock.month())
        parts = [
            f"{state['spans'].get('done', 0)} steps and {state['scores'].get('done', 0)} scores sent",
            f"{state['spans'].get(WAITING, 0) + state['scores'].get(WAITING, 0)} waiting",
            f"{state['spans'].get('refused', 0) + state['scores'].get('refused', 0)} refused",
            f"{sum(units.values())} units this month",
        ]
        if self._left_out:
            parts.append(f"{len(self._left_out)} trials NOT SENT")
        return ", ".join(parts)


def _get_repeats(meta: dict[str, Any]) -> str:
    """The same for a trial and its repetitions."""
    return str([meta.get(n) for n in ("run", "agent", "harness", "model", "task", "number")])


def _name_trial(meta: dict[str, Any], held_back: bool) -> str:
    task = str(meta["task"])
    if held_back:
        shown = task if suite.is_hidden(task) else suite.hide(task)
        return f"{meta['run']}/{shown}-{meta['number']}"
    return str(meta["trial_id"])
