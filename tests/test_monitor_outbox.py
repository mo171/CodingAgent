"""The way to Langfuse: whatever goes wrong there, nothing is lost and nothing goes twice."""

import ast
import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from unittest import mock

from evals.monitor.clock import Clock
from evals.monitor.fake_server import PUBLIC, SECRET, Bad, Failure
from evals.monitor.outbox import MAX_BYTES, AlreadyRunning, Outbox, unpack
from evals.monitor.spans import About, Span, get_trace_id
from tests.test_monitor import RECORD, ROOT, STEPS, MonitorTest, TrialWriter, write_whole_trial

SPANS = "/api/public/otel"
SCORES = "/api/public/scores"
LOOK = "/api/public/v2/observations"
NOW = 1_798_452_000 * 10**9


def kill(program: subprocess.Popen, state: Path) -> None:
    """On Windows the Python of a venv is a starter: the real one dies a moment later."""
    program.kill()
    program.wait()
    for _ in range(500):
        # Not Outbox.lock(): that would already start to repair the queue.
        lock = sqlite3.connect(state / "exporter.lock", timeout=0)
        try:
            lock.execute("begin exclusive")
            return
        except sqlite3.OperationalError:
            time.sleep(0.02)
        finally:
            lock.close()
    raise AssertionError("The killed exporter still holds the queue")


class FailureTests(MonitorTest):
    def send_whole(self, *failures: Failure, **options):
        write_whole_trial(self.runs)
        self.fake.plan.extend(failures)
        watcher = self.start(**options)
        self.assertTrue(watcher.run_once(patience=3000))
        self.check_whole()
        return watcher

    def check_whole(self):
        self.assertEqual(len(self.names()), STEPS)
        self.assertEqual(self.fake.scores and len(set(self.fake.order)), STEPS)
        self.assertFalse((self.folder / "state" / "refused.jsonl").exists())

    def get_bodies(self, path=SPANS):
        return [body for there, body in self.fake.bodies if there.startswith(path)]

    def test_errors_of_the_server(self):
        self.send_whole(*[Failure(status=status) for status in (500, 502, 503, 408)])

    def test_down_for_a_while(self):
        write_whole_trial(self.runs)
        self.fake.down = Failure(cut_before=True)
        watcher = self.start()
        self.settle(watcher, 300)
        self.assertEqual(self.names(), [])
        self.assertEqual(self.outbox.waiting("spans"), STEPS)
        # It must not hammer a server that has a problem.
        self.assertLess(len(self.fake.bodies), 30)
        self.fake.down = None
        self.assertTrue(watcher.run_once(patience=3000))
        self.check_whole()

    def test_cut_after_storing_is_not_sent_again(self):
        """Langfuse shows a step twice if it comes again after a while (tried 28 Dec 2026)."""
        self.send_whole(Failure(cut_after_storing=True, path=SPANS))
        self.assertEqual(len(self.get_bodies()), 1)
        self.assertEqual(self.fake.doubled, [])
        self.assertEqual(self.outbox.units(self.clock.month())["spans"], STEPS)

    def test_cut_before_storing_repeats_the_same_bytes(self):
        self.send_whole(Failure(cut_before=True, path=SPANS))
        first, second = self.get_bodies()
        self.assertEqual(first, second)

    def test_only_the_missing_part_is_sent_again(self):
        write_whole_trial(self.runs)
        self.fake.plan.append(Failure(cut_after_storing=True, path=SPANS))
        watcher = self.start()
        watcher.step()
        for key in self.fake.order[5:]:
            del self.fake.spans[key]
        del self.fake.order[5:]
        self.assertTrue(watcher.run_once())
        self.assertEqual(self.fake.doubled, [])
        self.check_whole()
        self.assertEqual(self.outbox.units(self.clock.month())["spans"], STEPS)
        self.assertEqual(self.outbox.state()["spans"], {"done": STEPS})

    def test_killed_before_the_answer_was_noted(self):
        write_whole_trial(self.runs)
        watcher = self.start()
        with mock.patch.object(self.outbox, "accept", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                watcher.step()
        self.assertTrue(self.start().run_once())
        self.assertEqual(self.fake.doubled, [])
        self.check_whole()

    def test_it_does_not_look_after_a_clear_no(self):
        """The server said that it took nothing."""
        self.send_whole(Failure(status=429, headers={"Retry-After": "1"}, path=SPANS))
        self.assertEqual(self.get_bodies(LOOK), [])

    def test_down_while_it_looks(self):
        self.send_whole(
            Failure(cut_after_storing=True, path=SPANS),
            *[Failure(status=status, path=LOOK) for status in (500, 429)],
            Failure(cut_before=True, path=LOOK),
        )
        self.assertEqual(self.fake.doubled, [])

    def test_an_answer_that_takes_too_long(self):
        with mock.patch("evals.monitor.api.TIMEOUT", 0.2):
            self.send_whole(Failure(seconds=0.6, path=SPANS))
            time.sleep(0.6)  # the first one still arrives

    def test_too_many_requests_waits_as_long_as_told(self):
        write_whole_trial(self.runs)
        headers = {"Retry-After": "42"}
        self.fake.plan.append(Failure(status=429, headers=headers, path=SPANS))
        watcher = self.start()
        self.settle(watcher, 42)
        self.assertEqual(len(self.get_bodies()), 1)
        self.settle(watcher, 2)
        self.assertEqual(len(self.names()), STEPS)

    def test_a_wrong_key_loses_nothing(self):
        write_whole_trial(self.runs)
        with self.listen() as logs:
            self.settle(self.start(secret="sk-lf-wrong"), 5)
        self.assertIn("401", "\n".join(logs.output))
        self.assertNotIn("sk-lf-wrong", "\n".join(logs.output))
        self.assertEqual(self.outbox.waiting("spans"), STEPS)
        self.assertTrue(self.start().run_once(patience=3000))
        self.check_whole()

    def test_an_address_that_gives_a_page_took_nothing(self):
        self.send_whole(Failure(status=200, headers={"Content-Type": "text/html"}, path=SPANS))

    def test_a_refused_step_does_not_take_the_others_with_it(self):
        real = self.fake._take_spans

        def refuse_one(body):
            if '"name": "grep", "kind"' in json.dumps(body):
                raise Bad("this one is bad")
            return real(body)

        self.fake._take_spans = refuse_one
        write_whole_trial(self.runs)
        self.assertTrue(self.start().run_once(patience=3000))
        self.assertEqual(len(self.names()), STEPS - 1)
        lines = (self.folder / "state" / "refused.jsonl").read_text("utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("this one is bad", json.loads(lines[0])["problem"])
        self.assertEqual(json.loads(lines[0])["entries"][0]["name"], "grep")
        # And it does not count as used, because it was not taken.
        self.assertEqual(self.outbox.units(self.clock.month())["spans"], STEPS - 1)

    def test_what_was_refused_can_be_sent_after_the_repair(self):
        trial = TrialWriter(self.runs)
        trial.agent().call("Done.")
        self.fake.plan.append(Failure(status=400, path=SPANS))
        watcher = self.start()
        watcher.step()
        month = self.clock.month()
        self.assertEqual(self.outbox.state()["spans"], {"refused": 1})
        self.assertEqual(self.outbox.units(month)["spans"], 0)
        watcher.step()  # by itself it does not go again
        self.assertEqual(len(self.get_bodies()), 1)

        self.assertEqual(self.outbox.wait_again(), 1)
        watcher.step()
        self.assertEqual(self.names(), ["model call"])
        self.assertEqual(self.get_bodies()[0], self.get_bodies()[1])
        self.assertEqual(self.outbox.units(month), {"traces": 1, "spans": 1, "scores": 0})
        self.assertEqual(self.outbox.state()["spans"], {"done": 1})
        self.assertEqual(self.outbox.wait_again(), 0)

    def test_refused_scores_count_once_after_the_repair(self):
        write_whole_trial(self.runs)
        watcher = self.start()
        # Each part of the list is refused as well, down to single scores.
        self.fake.plan += [Failure(status=400, path=SCORES) for _ in range(19)]
        self.assertTrue(watcher.run_once())
        self.assertEqual(self.fake.scores, {})
        self.assertEqual(self.outbox.units(self.clock.month())["scores"], 0)
        self.assertEqual(self.outbox.wait_again(), 10)
        self.assertTrue(watcher.run_once())
        self.assertEqual(len(self.fake.scores), 10)
        self.assertEqual(self.outbox.units(self.clock.month())["scores"], 10)

    def test_too_large_is_sent_in_parts(self):
        self.send_whole(Failure(status=413, path=SPANS))

    def test_a_partial_success_is_not_repeated_but_visible(self):
        write_whole_trial(self.runs)
        self.fake.plan.append(Failure(reject=2, path=SPANS))
        self.assertTrue(self.start().run_once())
        self.assertEqual(len(self.get_bodies()), 1)
        line = json.loads((self.folder / "state" / "refused.jsonl").read_text("utf-8"))
        self.assertIn("2 of these steps", line["problem"])

    def test_rejected_scores_are_not_repeated_but_visible(self):
        write_whole_trial(self.runs)
        watcher = self.start()
        self.outbox.remember("score config ids", {"solved": "does not exist"})
        self.assertTrue(watcher.run_once())
        self.assertEqual(len(self.get_bodies(SCORES)), 1)
        self.assertNotIn("solved", [score["name"] for score in self.fake.scores.values()])
        self.assertIn("unknown config", (self.folder / "state" / "refused.jsonl").read_text("utf-8"))

    def test_a_bad_payload_does_not_hold_up_the_next(self):
        trials = [write_whole_trial(self.runs, number=number) for number in (1, 2)]
        self.fake.plan.append(Failure(status=500, path=SPANS))
        self.settle(self.start(), 25)
        self.assertEqual(len(self.names()), 2 * STEPS)
        self.assertEqual(self.fake.order[0][0], get_trace_id(trials[1].meta))


class QueueTests(MonitorTest):
    ABOUT = About("a" * 32, "t", "s", "evals", "b" * 16)

    def put(self, count: int, text="x") -> int:
        spans = [
            Span(f"{number:016x}", None, "step", "span", NOW, NOW, input=[text, number])
            for number in range(count)
        ]
        return self.outbox.put(self.gate.spans("codingagent", False, self.ABOUT, spans))

    def test_two_exporters_at_once(self):
        self.start()
        second = Outbox(self.folder / "state", self.clock)
        self.addCleanup(second.close)
        with self.assertRaises(AlreadyRunning):
            second.lock()

    def test_a_killed_exporter_frees_the_queue(self):
        code = (
            "import sys, time; from pathlib import Path\n"
            "from evals.monitor.outbox import Outbox\n"
            "outbox = Outbox(Path(sys.argv[1])); outbox.lock(); print('ready', flush=True)\n"
            "time.sleep(60)"
        )
        command = [sys.executable, "-c", code, str(self.folder / "state")]
        with subprocess.Popen(command, stdout=subprocess.PIPE, cwd=ROOT) as other:
            other.stdout.readline()
            with self.assertRaises(AlreadyRunning):
                self.start()
            kill(other, self.folder / "state")
        self.start()

    def test_only_what_passed_the_gate_gets_in(self):
        self.start()
        with self.assertRaises(TypeError):
            self.outbox.put({"kind": "spans"})
        makers = [
            file.name
            for file in (ROOT / "evals" / "monitor").glob("*.py")
            for node in ast.walk(ast.parse(file.read_text("utf-8")))
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Admitted"
        ]
        self.assertEqual(set(makers), {"privacy.py"})

    def test_the_same_step_is_queued_once(self):
        self.start()
        self.assertEqual(self.put(3), 3)
        self.assertEqual(self.put(5), 2)

    def test_batches_stay_below_the_limit_of_langfuse(self):
        self.start()
        self.put(150, "ä" * 19_000)
        sizes = []
        while payload := self.outbox.next("spans", self.clock.now()):
            sizes.append(len(gzip.decompress(payload.body)))
            self.outbox.accept(payload)
        self.assertGreater(len(sizes), 1)
        self.assertLess(max(sizes), MAX_BYTES * 1.1)

    def test_the_queue_holds_the_payload_before_the_first_attempt(self):
        self.start()
        self.put(1)
        payload = self.outbox.next("spans", self.clock.now())
        self.assertEqual(unpack("spans", payload.body)[0]["name"], "step")
        self.assertEqual(self.fake.bodies, [])


class UnitTests(MonitorTest):
    def test_units_are_counted_once(self):
        write_whole_trial(self.runs)
        self.fake.plan.append(Failure(status=500))
        self.start().run_once(patience=3000)
        units = self.outbox.units(self.clock.month())
        self.assertEqual(units, {"traces": 1, "spans": STEPS, "scores": len(self.fake.scores)})

    def test_over_the_limit_only_scores_go(self):
        for number in (1, 2):
            write_whole_trial(self.runs, number=number)
        watcher = self.start(limit=10)
        with self.listen() as logs:
            self.assertFalse(watcher.run_once())
        self.assertIn("The limit of 10 units is reached", "\n".join(logs.output))
        self.assertEqual(len({score["traceId"] for score in self.fake.scores.values()}), 2)
        self.assertGreater(self.outbox.waiting("spans"), 0)
        # They are kept, and go when there is room again.
        self.clock.sleep(40 * 24 * 3600)
        self.assertTrue(self.start(limit=1000).run_once())
        self.assertEqual(len(self.names()), 2 * STEPS)

    def test_a_warning_before_the_limit(self):
        write_whole_trial(self.runs)
        watcher = self.start(limit=30)
        with self.listen() as logs:
            watcher.run_once()
            watcher.step()
        self.assertIn("of 30 units of this month are used", "\n".join(logs.output))


class ProcessTests(MonitorTest):
    def test_a_kill_between_storing_and_the_answer(self):
        """What a busy computer does by chance, every time."""
        main = TrialWriter(self.runs).agent()
        main.call("Done.")
        self.fake.plan.append(Failure(silent_after_storing=30, path=SPANS))
        command = [sys.executable, "-m", "evals.monitor", "--watch", "--interval", "0.1"]
        command += ["--runs-folder", str(self.runs), "--state", str(self.folder / "state")]
        with subprocess.Popen(
            command, cwd=ROOT, env=self.get_env(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as program:
            self.addCleanup(program.kill)
            self.wait_for(1)
            kill(program, self.folder / "state")
        watcher = self.start()
        self.assertEqual(self.outbox.waiting("spans"), 1)
        main.trial.end()
        self.assertTrue(watcher.run_once())
        self.assertEqual(self.names(), ["model call", "agent"])
        self.assertEqual(self.fake.doubled, [])

    def get_env(self) -> dict[str, str]:
        return os.environ | {
            "LANGFUSE_PUBLIC_KEY": PUBLIC,
            "LANGFUSE_SECRET_KEY": SECRET,
            "LANGFUSE_BASE_URL": self.fake.url,
        }

    def test_a_growing_trial_is_there_within_seconds(self):
        """The real program, next to a trial that does not know about it."""
        env = self.get_env()
        command = [sys.executable, "-m", "evals.monitor", "--watch", "--interval", "0.1"]
        command += ["--runs-folder", str(self.runs), "--state", str(self.folder / "live")]
        with subprocess.Popen(
            command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as program:
            self.addCleanup(program.kill)
            program.stdout.readline()
            trial = TrialWriter(self.runs)
            main = trial.agent()
            main.call(calls=[("shell", {"command": "ls"})])
            self.assertLess(self.wait_for(1), 3)
            main.tool("a.py")
            self.assertLess(self.wait_for(2), 3)
            kill(program, self.folder / "live")  # in the middle
        main.call("Done.").end()
        trial.end(RECORD)
        done = subprocess.run(
            [*command[:3], "--once", *command[6:]], cwd=ROOT, env=env, capture_output=True
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.names(), ["model call", "shell", "model call", "agent"])
        self.assertEqual(self.fake.doubled, [])

    def wait_for(self, count: int) -> float:
        clock = Clock()
        started = clock.now()
        while len(self.fake.order) < count and clock.now() - started < 10:
            time.sleep(0.02)
        self.assertEqual(len(self.fake.order), count)
        return clock.now() - started
