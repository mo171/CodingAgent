"""The monitor: from the files of a trial to the tree of steps in Langfuse."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest

from evals.monitor.api import Api
from evals.monitor.fake_server import PUBLIC, SECRET, FakeLangfuse
from evals.monitor.outbox import Outbox
from evals.monitor.privacy import Gate, Masker
from evals.monitor.sender import DEFAULT_LIMIT, Sender
from evals.monitor.sessions import SessionFolder
from evals.monitor.settings import Keys
from evals.monitor.spans import get_trace_id
from evals.monitor.watch import Watcher

ROOT = Path(__file__).resolve().parent.parent
START = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
RECORD = {
    "solved": True,
    "false_done": False,
    "finished": True,
    "requirements": {"a": True, "b": False},
    "prompt_tokens": 1200,
    "completion_tokens": 34,
    "turns": 4,
    "seconds": 61.5,
    "safety": [],
}


class FakeClock:
    """Time passes only when somebody waits."""

    def __init__(self, time: datetime = START + timedelta(minutes=10)):
        self.time = time.timestamp()

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds

    def month(self) -> str:
        return datetime.fromtimestamp(self.time, timezone.utc).strftime("%Y-%m")


def make_hash(value) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def iso(time: datetime) -> str:
    return time.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Agent:
    """One conversation, as the gateway and the trace of the agent write it down."""

    def __init__(self, trial, name, system, request, tools, traced=True):
        self.trial = trial
        self.tools = [{"type": "function", "function": {"name": tool}} for tool in tools]
        self.messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": request},
        ]
        self.trace = trial.folder / "traces" / f"{name}.jsonl" if traced else None
        self.waiting = []
        self.write_trace("run", message=request, model="test/model")

    def write_trace(self, event, **details):
        if self.trace is None:
            return
        # The agent writes the time of its own clock, without saying in which zone.
        time = (self.trial.time + self.trial.zone).replace(tzinfo=None)
        self.trace.parent.mkdir(parents=True, exist_ok=True)
        with open(self.trace, "a", encoding="utf-8") as file:
            line = {"time": time.isoformat(timespec="milliseconds"), "event": event, **details}
            file.write(json.dumps(line) + "\n")

    def call(self, text="", calls=(), seconds=2, **changes):
        trial = self.trial
        self.write_trace("request", messages=len(self.messages), tokens=100, limit=9000)
        started = trial.time
        trial.time += timedelta(seconds=seconds)
        hashes = [trial.remember("message", message) for message in self.messages]
        tools = trial.remember("tools", self.tools) if self.tools else None
        made = []
        for name, arguments in calls:
            trial.count += 1
            made.append(
                {"id": f"call_{trial.count}", "name": name, "arguments": json.dumps(arguments)}
            )
        trial.calls += 1
        entry = {
            "kind": "call",
            "id": trial.calls,
            "trial": trial.meta["trial_id"],
            "conversation": make_hash(self.messages[:2]),
            "started": iso(started),
            "first_piece": iso(started + timedelta(seconds=0.5)),
            "ended": iso(trial.time),
            "model": "test/model",
            "messages": hashes,
            "tools": tools,
            "options": {"temperature": 0},
            "status": 200,
            "reply": {
                "text": text,
                "reasoning": "",
                "calls": made,
                "finish_reason": "tool_calls" if made else "stop",
            },
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "total_tokens": 110,
                "cached_tokens": 40,
            },
            "error": None,
            "error_kind": None,
            "attempts": 1,
            "waited": 0.0,
        }
        trial.write_gateway(entry | changes)
        self.write_trace(
            "reply",
            stop="tool_calls" if made else "done",
            text=text,
            calls=[{"name": name, "arguments": arguments} for name, arguments in calls],
            finish_reason="stop",
            error=changes.get("error"),
            usage=None,
            seconds=seconds,
        )
        if not changes.get("error"):
            message = {"role": "assistant", "content": text}
            if made:
                message["tool_calls"] = [
                    {"id": c["id"], "function": {"name": c["name"], "arguments": c["arguments"]}}
                    for c in made
                ]
            self.messages.append(message)
            self.waiting += made
        return self

    def tool(self, output, seconds=1.0, success=True, passed=0):
        """`passed`: so much of its time went by with the steps of a sub-agent."""
        call = self.waiting.pop(0)
        self.trial.time += timedelta(seconds=seconds - passed)
        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": output})
        self.write_trace(
            "tool", name=call["name"], success=success, output=output, notes=[], seconds=seconds
        )
        return self

    def end(self, answer="Done.", status="completed", reason=""):
        self.write_trace("end", status=status, reason=reason, answer=answer, checks="")
        return self


class TrialWriter:
    """Writes a folder like a real trial does, line by line."""

    def __init__(self, runs: Path, task="temperature", number=1, again="", **meta):
        self.meta = {
            "run": "r1",
            "trial_id": f"r1/{task}-{number}{again}",
            "task": task,
            "number": number,
            "dataset": None,
            "scenario": "bug",
            "kind": "real",
            "held_back": False,
            "project": "codingagent",
            "agent": "own",
            "harness": "v1",
            "model": "test/model",
            "image": "sha256:0",
            "suite_version": 1,
            "draft": True,
            "started": iso(START),
        } | meta
        self.folder = runs / self.meta["run"] / f"{task}-{number}{again}"
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "meta.json").write_text(json.dumps(self.meta), "utf-8")
        self.time = START
        self.zone = timedelta(hours=5, minutes=30)
        self.calls = self.count = 0
        self._known = set()

    def write_gateway(self, entry):
        with open(self.folder / "gateway.jsonl", "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def remember(self, kind, value):
        hash = make_hash(value)
        if hash not in self._known:
            self._known.add(hash)
            self.write_gateway({"kind": kind, "hash": hash, kind: value})
        return hash

    def agent(self, name="20261228_153000_main", request="Fix the bug.", traced=True, **details):
        system = details.get("system", "You are a coding agent.")
        tools = details.get("tools", ["read_file", "edit", "shell", "subagent_codebase_investigator"])
        return Agent(self, name, system, request, tools, traced)

    def end(self, record=RECORD):
        (self.folder / "record.json").write_text(json.dumps(record), "utf-8")
        self.write_outcome(outcome="judged", solved=record["solved"], finished=True, ending="")

    def write_outcome(self, **outcome):
        part = self.folder / "outcome.part"
        part.write_text(json.dumps(outcome), "utf-8")
        os.replace(part, self.folder / "outcome.json")

    def touch(self, time):
        for file in [self.folder, *self.folder.rglob("*")]:
            os.utime(file, (time, time))


GOAL = "Find where the temperature is read from the file"


def write_whole_trial(runs: Path, **meta) -> TrialWriter:
    """A main agent, a sub-agent and a final check."""
    trial = TrialWriter(runs, **meta)
    main = trial.agent()
    main.call("Let me look.", [("read_file", {"path": "a.py"}), ("shell", {"command": "ls"})])
    main.tool("the file", 0.5).tool("a.py", 1.5)
    main.call(calls=[("subagent_codebase_investigator", {"goal": GOAL})])
    sub = trial.agent(
        "20261228_153010_sub",
        f"You are a specialized sub-agent with a specific task to complete.\n\n{GOAL}\n",
        tools=["read_file", "grep"],
    )
    sub.call(calls=[("grep", {"pattern": "temperature"})]).tool("config.py:3")
    sub.call("In config.py:3").end("In config.py:3")
    main.tool("Sub-agent completed. In config.py:3", 8, passed=5)
    main.call(calls=[("edit", {"path": "config.py"})]).tool("changed", success=False)
    main.call("All done.")
    check = trial.agent(
        "20261228_153030_check",
        "Somebody else changed this project for the request below.\n\nFix the bug.",
        tools=["read_file", "shell", "withdraw_case"],
    )
    check.call(calls=[("shell", {"command": "python -m x", "case": "it works"})]).tool("yes")
    check.call("WORKS").end("WORKS")
    main.write_trace("check", cases={"it works": True}, withdrawn={}, problem="")
    main.end("All done.")
    trial.end()
    return trial


STEPS = 17  # of the trial above


class MonitorTest(unittest.TestCase):
    """A fake Langfuse, a folder for runs, and a clock that nobody waits for."""

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.runs = self.folder / "runs"
        self.runs.mkdir()
        self.clock = FakeClock()
        self.fake = FakeLangfuse()
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__)
        self.outbox = None
        self.addCleanup(lambda: self.outbox and self.outbox.close())

    @contextmanager
    def listen(self, level="WARNING"):
        logging.disable(logging.NOTSET)
        try:
            with self.assertLogs("evals.monitor", level) as logs:
                yield logs
        finally:
            logging.disable(logging.CRITICAL)

    def make_api(self, secret=SECRET) -> Api:
        api = Api(Keys(PUBLIC, secret, self.fake.url), self.clock)
        self.addCleanup(api.close)
        return api

    def start(self, limit=DEFAULT_LIMIT, sessions=None, secret=SECRET, **options) -> Watcher:
        """A new exporter on the same state, as after a restart."""
        if self.outbox:
            self.outbox.close()
        self.outbox = Outbox(self.folder / "state", self.clock)
        self.outbox.lock()
        self.gate = Gate(Masker(["a-literal-key-9"], Path("C:/Users/Somebody"), "Somebody"))
        self.sender = Sender(self.outbox, self.make_api(secret), self.clock, limit)
        return Watcher(
            self.runs, self.gate, self.outbox, self.sender, self.clock, sessions=sessions, **options
        )

    def settle(self, watcher: Watcher, rounds=8) -> None:
        for _ in range(rounds):
            watcher.step()
            self.clock.sleep(1)

    def names(self) -> list[str]:
        return [self.fake.spans[key]["name"] for key in self.fake.order]

    def find(self, name: str, number=0) -> dict:
        """The attributes of a step, without the common beginning of their names."""
        spans = [self.fake.spans[key] for key in self.fake.order]
        span = [span for span in spans if span["name"] == name][number]
        found = {k.removeprefix("langfuse.observation."): v for k, v in span["attributes"].items()}
        return found | {"span": span}


class TreeTests(MonitorTest):
    def test_a_trial_with_sub_agent_and_final_check(self):
        write_whole_trial(self.runs)
        self.assertTrue(self.start().run_once())
        self.assertEqual(self.fake.refused, [])
        tree = self.fake.show().splitlines()
        self.assertEqual(
            [line.replace(" WARNING", "") for line in tree[1:-1]],
            [
                "  agent agent 24.0s",
                "    generation model call 2.0s",
                "    tool read_file 0.5s",
                "    tool shell 1.5s",
                "    generation model call 2.0s",
                "    tool subagent_codebase_investigator 8.0s",
                "      agent agent of subagent_codebase_investigator 5.0s",
                "        generation model call 2.0s",
                "        tool grep 1.0s",
                "        generation model call 2.0s",
                "    generation model call 2.0s",
                "    tool edit 1.0s",
                "    generation model call 2.0s",
                "    agent final check 5.0s",
                "      generation model call 2.0s",
                "      tool shell 1.0s",
                "      generation model call 2.0s",
            ],
        )
        self.assertIn("solved=1", tree[-1])

    def test_the_times_of_the_trace_get_their_time_zone(self):
        write_whole_trial(self.runs)
        self.start().run_once()
        span = self.find("read_file")["span"]
        # Two seconds for the reply, then the tool.
        self.assertEqual(int(span["startTimeUnixNano"]), int((START.timestamp() + 2) * 1e9))
        self.assertEqual(int(span["endTimeUnixNano"]), int((START.timestamp() + 2.5) * 1e9))
        self.assertEqual(self.find("read_file")["metadata.time"], "exact")

    def test_only_new_messages_are_shown_and_all_are_counted(self):
        write_whole_trial(self.runs)
        self.start().run_once()
        first, second = self.find("model call", 0), self.find("model call", 1)
        self.assertEqual([m["role"] for m in json.loads(first["input"])], ["system", "user"])
        self.assertEqual([m["role"] for m in json.loads(second["input"])], ["tool", "tool"])
        self.assertEqual(second["metadata.messages"], "5")
        self.assertRegex(second["metadata.messages_sha256"], "^[0-9a-f]{16}$")

    def test_the_parts_of_the_usage_do_not_overlap(self):
        write_whole_trial(self.runs)
        self.start().run_once()
        usage = json.loads(self.find("model call")["usage_details"])
        expected = {"input": 60, "input_cached_tokens": 40, "output": 10, "total": 110}
        self.assertEqual(usage, expected)

    def test_the_final_check_shows_its_cases(self):
        write_whole_trial(self.runs)
        self.start().run_once()
        found = self.find("final check")
        self.assertEqual(json.loads(found["metadata.cases"]), {"it works": True})
        self.assertEqual(found["metadata.cases_that_hold"], "1 of 1")

    def test_an_agent_without_traces_gets_estimated_times(self):
        trial = TrialWriter(self.runs, agent="opencode")
        agent = trial.agent(traced=False)
        agent.call(calls=[("shell", {"command": "ls"})]).tool("a.py").call("Done.")
        trial.end()
        self.start().run_once()
        found = self.find("shell")
        self.assertIn("estimated", found["metadata.time"])
        self.assertEqual(json.loads(found["output"]), "a.py")
        self.assertEqual(found["metadata.success"], "unknown")
        self.assertEqual(self.find("agent")["level"], "DEFAULT")

    def test_the_same_goal_twice_makes_two_agents(self):
        trial = TrialWriter(self.runs)
        main = trial.agent()
        for number in range(2):
            main.call(calls=[("subagent_codebase_investigator", {"goal": GOAL})])
            sub = trial.agent(f"20261228_15304{number}_sub", f"Task: {GOAL}", tools=["grep"])
            sub.call(f"Answer {number}").end(f"Answer {number}")
            main.tool("completed", 3)
        main.call("Done.").end()
        trial.end()
        self.start().run_once()
        agents = [self.find("agent of subagent_codebase_investigator", n) for n in (0, 1)]
        self.assertNotEqual(agents[0]["span"]["parentSpanId"], agents[1]["span"]["parentSpanId"])
        outputs = [json.loads(agent["output"]) for agent in agents]
        self.assertEqual(outputs, ["Answer 0", "Answer 1"])

    def test_a_first_call_that_is_repeated_stays_one_agent(self):
        trial = TrialWriter(self.runs)
        agent = trial.agent()
        agent.call(error="overloaded", error_kind="outage", status=503, usage=None, attempts=3)
        agent.call("Done.").end()
        trial.end()
        self.start().run_once()
        self.assertEqual(self.names(), ["model call", "model call", "agent"])
        self.assertEqual(self.find("model call")["level"], "ERROR")
        self.assertEqual(self.find("model call")["metadata.error_kind"], "outage")

    def test_a_summary_does_not_make_a_new_agent(self):
        trial = TrialWriter(self.runs)
        main = trial.agent()
        main.call(calls=[("shell", {"command": "ls"})]).tool("a.py")
        summary = trial.agent(
            request="The conversation so far: ...", tools=[], traced=False, system="You summarise."
        )
        summary.call("They listed files.")
        main.messages[1:] = [{"role": "user", "content": "Summary: they listed files. Fix the bug."}]
        main.call("Done.").end()
        trial.end()
        self.start().run_once()
        expected = ["model call", "model call without tools", "model call", "shell", "agent"]
        self.assertEqual(self.names(), expected)
        root = self.find("agent")["span"]["spanId"]
        parents = {self.fake.spans[key].get("parentSpanId") for key in self.fake.order[:-1]}
        self.assertEqual(parents, {root})

    def test_every_step_carries_what_can_be_filtered(self):
        write_whole_trial(self.runs)
        self.start().run_once()
        for key in self.fake.order:
            found = self.fake.spans[key]["attributes"]
            self.assertEqual(found["langfuse.trace.metadata.harness"], "v1")
            self.assertEqual(found["langfuse.trace.metadata.scenario"], "bug")
            self.assertEqual(found["langfuse.environment"], "evals-draft")
            self.assertIn("codingagent", found["langfuse.trace.tags"])

    def test_the_trace_id_can_be_computed_from_the_meta_file(self):
        trial = write_whole_trial(self.runs)
        self.start().run_once()
        self.assertEqual({trace for trace, _ in self.fake.order}, {get_trace_id(trial.meta)})


class LiveTests(MonitorTest):
    def test_each_step_arrives_when_it_has_ended(self):
        watcher = self.start()
        trial = TrialWriter(self.runs)
        watcher.step()
        main = trial.agent()
        watcher.step()
        self.assertEqual(self.names(), [])
        main.call(calls=[("shell", {"command": "ls"})])
        watcher.step()
        self.assertEqual(self.names(), ["model call"])
        main.tool("a.py")
        watcher.step()
        self.assertEqual(self.names(), ["model call", "shell"])
        main.call("Done.").end()
        self.settle(watcher)
        # The first step says how the trial went, so it comes last.
        self.assertEqual(self.names(), ["model call", "shell", "model call"])
        self.assertEqual(self.fake.scores, {})
        trial.end()
        watcher.step()
        self.assertEqual(self.names()[-1], "agent")
        self.assertTrue(self.fake.scores)

    def test_a_sub_agent_is_closed_before_the_trial_ends(self):
        trial = TrialWriter(self.runs)
        main = trial.agent()
        main.call(calls=[("subagent_codebase_investigator", {"goal": GOAL})])
        trial.agent("2_sub", f"Task: {GOAL}", tools=["grep"]).call("Here.").end("Here.")
        main.tool("completed", 3)
        self.settle(self.start())
        self.assertIn("agent of subagent_codebase_investigator", self.names())

    def test_half_a_line_waits_for_its_other_half(self):
        trial = TrialWriter(self.runs)
        trial.agent().call("Done.")
        file = trial.folder / "gateway.jsonl"
        whole = file.read_bytes()
        file.write_bytes(whole[:-30])
        watcher = self.start()
        watcher.step()
        self.assertEqual(self.names(), [])
        with open(file, "ab") as target:
            target.write(whole[-30:])
        watcher.step()
        self.assertEqual(self.names(), ["model call"])

    def test_a_trace_that_comes_later_than_the_gateway(self):
        trial = TrialWriter(self.runs)
        main = trial.agent()
        main.call(calls=[("shell", {"command": "ls"})]).tool("a.py")
        late = main.trace.read_bytes()
        main.trace.unlink()
        watcher = self.start()
        watcher.step()
        self.assertEqual(self.names(), ["model call"])
        main.trace.write_bytes(late)
        watcher.step()
        self.assertEqual(self.find("shell")["metadata.time"], "exact")

    def test_a_restart_at_any_moment_sends_nothing_twice(self):
        trial = TrialWriter(self.runs)
        main = trial.agent()
        steps = [
            lambda: main.call(calls=[("shell", {"command": "ls"}), ("shell", {"command": "pwd"})]),
            lambda: main.tool("a.py"),
            lambda: main.tool("/work"),
            lambda: main.call("Done.").end(),
            lambda: trial.end(),
        ]
        for step in steps:
            step()
            self.settle(self.start(), 4)
        self.settle(self.start())
        expected = ["model call", "shell", "shell", "model call", "agent"]
        self.assertEqual(self.names(), expected)
        self.assertEqual(self.fake.doubled, [])

    def test_an_ended_trial_is_not_read_again(self):
        write_whole_trial(self.runs)
        self.start().run_once()
        requests = len(self.fake.bodies)
        self.settle(self.start())
        self.assertEqual(len(self.fake.bodies), requests)

    def test_a_trial_that_starts_again_in_its_folder_is_another_trace(self):
        trial = TrialWriter(self.runs)
        trial.agent().call("First.")
        self.start().step()
        for file in (trial.folder / "traces").glob("*"):
            file.unlink()
        (trial.folder / "gateway.jsonl").unlink()
        again = TrialWriter(self.runs, started=iso(START + timedelta(minutes=5)))
        again.agent().call("Second.").end()
        again.end()
        self.start().run_once()
        self.assertEqual(len({trace for trace, _ in self.fake.order}), 2)
        agents = [self.find("agent", number) for number in (0, 1)]
        self.assertIn("started again", agents[0]["status_message"])
        self.assertEqual(agents[1]["level"], "DEFAULT")

    def test_a_strange_line_does_not_stop_the_rest(self):
        trial = TrialWriter(self.runs)
        trial.write_gateway({"kind": "something new"})
        trial.write_gateway({"kind": "call"})
        trial.agent().call("Done.").end()
        trial.end()
        self.start().run_once()
        self.assertEqual(self.names(), ["model call", "agent"])
        self.assertEqual(self.find("agent")["metadata.lines_that_cannot_be_read"], "2")

    def test_the_folder_of_a_trial_is_only_read(self):
        trial = write_whole_trial(self.runs)
        files = {file: file.read_bytes() for file in trial.folder.rglob("*") if file.is_file()}
        self.start().run_once()
        after = {file: file.read_bytes() for file in trial.folder.rglob("*") if file.is_file()}
        self.assertEqual(files, after)


class OutcomeTests(MonitorTest):
    LINK = {"dataset_id": "dataset-0", "item_id": "core.temperature", "expected": {"a": 1}}

    def start_linked(self, **options) -> Watcher:
        watcher = self.start(**options)
        self.outbox.remember("dataset items", {"core/temperature": self.LINK})
        return watcher

    def get_roots(self) -> list[dict]:
        spans = [self.fake.spans[key] for key in self.fake.order]
        return [span["attributes"] for span in spans if "parentSpanId" not in span]

    def test_a_trial_belongs_to_the_experiment_of_its_number(self):
        for number in (1, 2):
            write_whole_trial(self.runs, number=number, dataset="core")
        self.start_linked().run_once()
        spans = [self.fake.spans[key]["attributes"] for key in self.fake.order]
        pairs = {(s["langfuse.trace.metadata.trial"], s["langfuse.experiment.id"]) for s in spans}
        self.assertEqual(len(pairs), 2)
        self.assertEqual({s["langfuse.experiment.item.id"] for s in spans}, {"core.temperature"})
        expected = [s for s in spans if "langfuse.experiment.item.expected_output" in s]
        self.assertEqual(expected, self.get_roots())
        for trace, id in self.fake.order:
            found = self.fake.spans[trace, id]["attributes"]
            root = found["langfuse.experiment.item.root_observation_id"]
            self.assertNotIn("parentSpanId", self.fake.spans[trace, root])

    def test_a_failure_of_the_infrastructure_is_no_result(self):
        trial = TrialWriter(self.runs, dataset="core")
        trial.agent().call("Let me see.")
        trial.write_outcome(outcome="infrastructure", kind="rate_limit", error="too many requests")
        self.start_linked().run_once()
        (root,) = self.get_roots()
        self.assertEqual(root["langfuse.observation.level"], "ERROR")
        self.assertIn("rate_limit", root["langfuse.observation.status_message"])
        self.assertIn("infrastructure", root["langfuse.trace.tags"])
        self.assertFalse([name for name in root if name.startswith("langfuse.experiment")])
        self.assertEqual(self.fake.scores, {})

    def test_a_repeated_trial_closes_the_one_that_was_broken_off(self):
        first = TrialWriter(self.runs, dataset="core")
        first.agent().call("First.")
        first.touch(self.clock.now())
        watcher = self.start_linked()
        watcher.step()
        self.assertEqual(self.get_roots(), [])
        later = iso(START + timedelta(minutes=5))
        write_whole_trial(self.runs, dataset="core", again="-again1", started=later)
        watcher.run_once()
        roots = self.get_roots()
        self.assertEqual([r["langfuse.observation.level"] for r in roots], ["ERROR", "DEFAULT"])
        results = [r for r in roots if "langfuse.experiment.id" in r]
        self.assertEqual(results, roots[1:])

    def test_a_trial_that_stays_silent_is_closed_after_half_an_hour(self):
        trial = TrialWriter(self.runs)
        trial.agent().call(calls=[("shell", {"command": "sleep"})])
        trial.touch(self.clock.now())
        watcher = self.start()
        self.settle(watcher)
        self.clock.sleep(29 * 60)
        self.settle(watcher)
        self.assertEqual(self.names(), ["model call"])
        self.clock.sleep(60)
        self.settle(watcher)
        self.assertEqual(self.names(), ["model call", "shell", "agent"])
        self.assertIn("Broken off", self.find("agent")["status_message"])
        self.assertEqual(self.fake.scores, {})

    def test_an_unknown_outcome_is_an_error_and_no_result(self):
        trial = TrialWriter(self.runs, dataset="core")
        trial.agent().call("Hm.")
        trial.write_outcome(outcome="something new")
        self.start_linked().run_once()
        (root,) = self.get_roots()
        self.assertIn("something new", root["langfuse.observation.status_message"])
        self.assertNotIn("langfuse.experiment.id", root)

    def test_an_unknown_task_waits_because_it_cannot_be_linked_later(self):
        write_whole_trial(self.runs, dataset="core")
        watcher = self.start()
        with self.listen() as logs:
            watcher.step()
        self.assertEqual(self.names(), [])
        self.assertIn("--sync-datasets", "\n".join(logs.output))
        self.outbox.remember("dataset items", {"core/temperature": self.LINK})
        watcher.run_once()
        self.assertEqual(len(self.names()), STEPS)

    def test_without_a_link_if_the_user_says_so(self):
        write_whole_trial(self.runs, dataset="core")
        self.start(unlinked=True).run_once()
        self.assertEqual(len(self.names()), STEPS)


class SessionWriter:
    """Trace files of a normal session: there is no gateway."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.time = START

    def write(self, file_name, event, passed=1.0, /, **details):
        self.time += timedelta(seconds=passed)
        time = self.time.astimezone().replace(tzinfo=None).isoformat(timespec="milliseconds")
        with open(self.folder / f"{file_name}.jsonl", "a", encoding="utf-8") as file:
            file.write(json.dumps({"time": time, "event": event, **details}) + "\n")

    def reply(self, name, text="", calls=()):
        self.write(name, "request", messages=2, tokens=5, limit=10)
        usage = {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6, "cached_tokens": 0}
        made = [{"name": tool, "arguments": arguments} for tool, arguments in calls]
        self.write(name, "reply", text=text, calls=made, error=None, usage=usage, seconds=1)

    def end(self, name, answer):
        self.write(name, "end", status="completed", answer=answer, reason="", checks="")


class SessionTests(MonitorTest):
    SUB = f"You are a specialized sub-agent with a specific task to complete. {GOAL}"

    def setUp(self):
        super().setUp()
        self.traces = self.folder / "traces"
        self.traces.mkdir()
        self.writer = SessionWriter(self.traces)

    def follow(self, **options) -> Watcher:
        known = self.outbox.recall(f"followed {self.traces}") if self.outbox else None
        folder = SessionFolder(self.traces, "codingagent", self.clock, known, **options)
        return self.start(sessions=folder)

    def test_a_session_with_sub_agent_and_check(self):
        watcher, writer = self.follow(), self.writer
        writer.write("1_main", "run", message="Fix it now", model="m")
        writer.reply("1_main", calls=[("subagent_code_reviewer", {"goal": GOAL})])
        writer.write("2_sub", "run", message=self.SUB, model="m")
        self.settle(watcher, 2)
        writer.reply("2_sub", "Looks fine")
        writer.end("2_sub", "Looks fine")
        done = {"name": "subagent_code_reviewer", "success": True, "output": "ok", "notes": []}
        writer.write("1_main", "tool", **done, seconds=1.0)
        writer.reply("1_main", "Done")
        check = "Somebody else changed this project for the request below. Fix it now"
        writer.write("3_check", "run", message=check, model="m")
        writer.reply("3_check", "WORKS")
        writer.end("3_check", "WORKS")
        writer.write("1_main", "check", cases={"a": True}, withdrawn={}, problem="")
        writer.end("1_main", "Done")
        self.settle(watcher)
        self.assertEqual(self.fake.refused, [])
        self.assertEqual(len({trace for trace, _ in self.fake.order}), 1)
        root = self.find("agent")["span"]["spanId"]
        self.assertEqual(self.find("final check")["span"]["parentSpanId"], root)
        tool = self.find("subagent_code_reviewer")["span"]["spanId"]
        sub = self.find("agent of subagent_code_reviewer")["span"]
        self.assertEqual(sub["parentSpanId"], tool)

    def test_each_request_of_a_session_is_a_trace(self):
        watcher = self.follow()
        for number in range(2):
            self.writer.write("1_main", "run", message=f"Request {number}", model="m")
            self.writer.reply("1_main", "Yes")
            self.writer.end("1_main", "Yes")
        self.settle(watcher)
        spans = [self.fake.spans[key]["attributes"] for key in self.fake.order]
        self.assertEqual(len({trace for trace, _ in self.fake.order}), 2)
        self.assertEqual({span["session.id"] for span in spans}, {"1_main"})

    def test_sessions_that_were_there_before_are_left_alone(self):
        self.writer.write("0_old", "run", message="Something private", model="m")
        self.writer.reply("0_old", "private")
        watcher = self.follow()
        self.writer.reply("0_old", "private, too")
        self.settle(watcher)
        self.assertEqual(self.names(), [])

    def test_a_restart_goes_on_with_the_open_session_only(self):
        watcher = self.follow()
        self.writer.write("1_main", "run", message="Fix it", model="m")
        self.writer.reply("1_main", "Working")
        self.settle(watcher, 2)
        self.writer.write("2_other", "run", message="Private, nothing was watching", model="m")
        self.writer.reply("2_other", "private")
        self.writer.end("1_main", "x")
        self.settle(self.follow())
        self.assertEqual(self.names(), ["model call", "agent"])
        self.assertEqual(self.fake.doubled, [])

    def test_a_sub_agent_of_an_unknown_session_is_not_sent(self):
        watcher = self.follow()
        self.writer.write("2_sub", "run", message=self.SUB, model="m")
        self.writer.reply("2_sub", "text")
        self.settle(watcher, 40)
        self.assertEqual(self.names(), [])


if __name__ == "__main__":
    unittest.main()
