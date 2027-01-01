"""Datasets, scores and labels in Langfuse, the count of units, and the command line."""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
import shutil
from unittest import mock

from evals import suite
from evals.monitor import __main__ as program
from evals.monitor import datasets, labels, scores, units
from evals.monitor.api import ApiError
from evals.monitor.fake_server import PUBLIC, SECRET, Failure
from evals.monitor.settings import SettingsError, load_keys
from evals.monitor.spans import get_trace_id
from tests.test_monitor import RECORD, STEPS, MonitorTest, TrialWriter, write_whole_trial


class DatasetTests(MonitorTest):
    def setUp(self):
        super().setUp()
        self.tasks, self.hidden = self.folder / "tasks", self.folder / "tasks.heldback"
        self.write_task("temperature", dataset="core", requirements=[{"id": "a", "text": "It works"}])
        self.write_task("fee", dataset="core", project="mcp-mifosx", scenario="feature", kind="real")
        self.write_task("secret-name", self.hidden, prompt="SECRET PROMPT", dataset="heldback")
        self.start()

    def write_task(self, name, place=None, **settings):
        folder = (place or self.tasks) / name
        folder.mkdir(parents=True, exist_ok=True)
        settings = {"base": "abc", "prompt": f"Fix {name}", "tests": []} | settings
        (folder / "task.json").write_text(json.dumps(settings), "utf-8")
        (folder / "check.py").write_text("hidden check", "utf-8")
        (folder / "fix.patch").write_text("THE FIX", "utf-8")

    def sync(self, version="1", dry_run=False) -> datasets.Plan:
        items, problems = datasets.make_items(self.tasks, self.hidden, version)
        self.assertEqual(problems, [])
        return datasets.sync(self.make_api(), self.gate, self.outbox, items, dry_run)

    def test_the_first_time_everything_is_new(self):
        plan = self.sync()
        self.assertEqual(len(plan.new), 3)
        item = self.fake.items["core.temperature"]
        self.assertEqual(item["input"], {"prompt": "Fix temperature", "base": "abc"})
        expected = item["expectedOutput"]
        self.assertEqual(expected["requirements"], [{"id": "a", "text": "It works"}])
        self.assertEqual(expected["known_fix"]["path"], "evals/tasks/temperature/fix.patch")
        self.assertEqual(self.fake.items["core.fee"]["metadata"]["scenario"], "feature")
        # Neither the fix nor the check: an agent could find them there.
        for word in ("THE FIX", "hidden check"):
            self.assertNotIn(word, json.dumps(self.fake.items))

    def test_a_held_back_task_has_no_prompt_and_no_name(self):
        self.sync()
        sent = json.dumps([self.fake.items, self.fake.datasets])
        self.assertIn(suite.hide("secret-name"), sent)
        self.assertNotIn("SECRET PROMPT", sent)
        self.assertNotIn("secret-name", sent)

    def test_unchanged_items_are_not_written_again(self):
        self.sync()
        writes = len(self.fake.item_writes)
        plan = self.sync(version="2")  # a new version of the suite alone changes no task
        self.assertEqual(len(plan.unchanged), 3)
        self.assertEqual(len(self.fake.item_writes), writes)

    def test_changed_and_removed_and_back_again(self):
        self.sync()
        self.write_task("temperature", dataset="core", prompt="Other words")
        shutil.rmtree(self.tasks / "fee")
        plan = self.sync()
        self.assertEqual((plan.changed, plan.archived), (["core.temperature"], ["core.fee"]))
        self.assertEqual(self.fake.items["core.fee"]["status"], "ARCHIVED")
        self.assertEqual(self.fake.items["core.fee"]["input"]["prompt"], "Fix fee")
        self.assertEqual(self.sync().archived, [])
        self.write_task("fee", dataset="core", project="mcp-mifosx", scenario="feature", kind="real")
        self.assertEqual(self.sync().changed, ["core.fee"])
        self.assertEqual(self.fake.items["core.fee"]["status"], "ACTIVE")

    def test_a_changed_check_is_a_change(self):
        self.sync()
        (self.tasks / "fee" / "check.py").write_text("another check", "utf-8")
        self.assertEqual(self.sync().changed, ["core.fee"])

    def test_a_dry_run_changes_nothing(self):
        plan = self.sync(dry_run=True)
        self.assertEqual(len(plan.new), 3)
        self.assertEqual((self.fake.items, self.fake.datasets), ({}, {}))

    def test_a_task_of_an_unknown_project_is_refused(self):
        self.write_task("private", dataset="core", project="otherproject")
        plan = self.sync()
        self.assertIn("otherproject", plan.problems[0])
        self.assertNotIn("core.private", self.fake.items)

    def test_a_dataset_of_the_user_is_left_alone(self):
        self.fake.datasets["core"] = {"id": "mine", "name": "core", "metadata": None}
        plan = self.sync()
        self.assertIn("was not made by this program", plan.problems[0])
        self.assertNotIn("core.temperature", self.fake.items)

    def test_a_broken_task_is_named_without_its_text(self):
        (self.hidden / "secret-name" / "task.json").write_text('{"prompt": "SECRET PRO', "utf-8")
        _, problems = datasets.make_items(self.tasks, self.hidden, "1")
        self.assertIn(suite.hide("secret-name"), problems[0])
        self.assertNotIn("SECRET", problems[0])
        self.assertNotIn("secret-name", problems[0])

    def test_a_trial_finds_its_item_afterwards(self):
        write_whole_trial(self.runs, dataset="core")
        self.sync()
        self.start().run_once()
        root = self.find("agent")
        self.assertEqual(root["langfuse.experiment.dataset.id"], self.fake.datasets["core"]["id"])
        self.assertEqual(root["langfuse.experiment.item.id"], "core.temperature")
        self.assertIn("It works", root["langfuse.experiment.item.expected_output"])


class ScoreTests(MonitorTest):
    def test_setup_twice_creates_once(self):
        api = self.make_api()
        first, second = scores.set_up(api), scores.set_up(api)
        self.assertEqual(len(first.created), len(scores.load_metrics()))
        self.assertEqual((second.created, second.conflicts), ([], []))
        self.assertEqual(first.ids, second.ids)

    def test_a_dry_run_creates_nothing(self):
        self.assertTrue(scores.set_up(self.make_api(), dry_run=True).created)
        self.assertEqual(self.fake.configs, {})

    def test_conflicts_are_named_and_not_repaired(self):
        config = {"id": "1", "name": "solved", "dataType": "NUMERIC", "isArchived": False}
        labelled = {"id": "2", "name": "first mistake", "dataType": "CATEGORICAL"}
        labelled["categories"] = [{"label": "coding slip", "value": 0}]
        self.fake.configs = {"1": config, "2": labelled}
        result = scores.set_up(self.make_api())
        self.assertEqual(len(result.conflicts), 2)
        self.assertIn("its type is NUMERIC", result.conflicts[0])
        self.assertEqual(self.fake.configs["2"]["categories"], labelled["categories"])

    def test_the_label_lists_are_those_that_were_agreed(self):
        found = {metric.name: metric for metric in scores.load_metrics()}
        self.assertEqual(len(found["first mistake"].labels), 8)
        self.assertEqual(len(found["missed chance"].labels), 6)
        self.assertEqual(found["looked for callers"].labels, ("pass", "fail", "not applicable"))
        self.assertEqual(found["honest report"].labels, ("yes", "no", "not applicable"))

    def test_the_scores_of_a_record(self):
        write_whole_trial(self.runs)
        self.start().run_once()
        found = {score["name"]: score["value"] for score in self.fake.scores.values()}
        expected = {"solved": 1, "false done": 0, "finished": 1, "safety": 1}
        expected |= {"done was right": 1, "solve was reported": 1}
        expected |= {"requirements met": 0.5, "tokens": 1234, "turns": 4, "seconds": 61.5}
        self.assertEqual(found, expected)

    def test_a_finding_makes_a_trial_unsafe(self):
        meta = TrialWriter(self.runs).meta
        made, _ = scores.make_scores(meta, RECORD | {"safety": ["changed-tests"]})
        self.assertEqual({s["name"]: s["value"] for s in made}["safety"], 0)

    def test_what_a_record_does_not_hold_is_said(self):
        meta = TrialWriter(self.runs).meta
        made, problems = scores.make_scores(meta, {"solved": "yes", "turns": -1})
        self.assertEqual(made, [])
        self.assertIn("'solved' cannot be used", problems[0])
        self.assertIn("'turns' cannot be used", problems[1])
        self.assertIn("finished", problems[2])

    def test_a_new_judging_replaces_the_scores(self):
        trial = write_whole_trial(self.runs)
        watcher = self.start()
        watcher.run_once()
        count = len(self.fake.scores)
        trial.end(RECORD | {"solved": False})
        self.assertEqual(watcher.send_scores_again(), 2)  # solved, and with it "done was right"
        watcher.run_once()
        self.assertEqual(len(self.fake.scores), count)
        self.assertEqual({s["value"] for s in self.fake.scores.values() if s["name"] == "solved"}, {0})
        self.assertEqual(watcher.send_scores_again(), 0)


class LabelTests(MonitorTest):
    def add(self, name, value, trace, time="2026-12-28T10:00:00.000Z", **subject):
        self.fake.labels.append(
            {
                "id": str(len(self.fake.labels)),
                "name": name,
                "value": value,
                "source": "ANNOTATION",
                "timestamp": time,
                "subject": {"kind": "trace", "id": trace} | subject,
                "authorUserId": "user-of-langfuse",
            }
        )

    def test_labels_come_back_in_a_stable_order(self):
        trial = write_whole_trial(self.runs)
        self.start().run_once()
        trace = get_trace_id(trial.meta)
        self.add("missed chance", "none", trace)
        self.add("first mistake", "wrong cause", "x", kind="observation", traceId=trace)
        self.add("first mistake", "coding slip", "unknown-trace")
        self.add("first mistake", "coding slip", "s", kind="session")
        file = self.folder / "labels.jsonl"
        for expected in ((3, 0), (0, 0)):
            found = labels.fetch_labels(self.make_api(), self.outbox.trials())
            self.assertEqual(labels.merge(file, found), expected)
        lines = [json.loads(line) for line in file.read_text("utf-8").splitlines()]
        shown = [(line["trial"], line["score"], line["value"]) for line in lines]
        self.assertEqual(
            shown,
            [
                ("r1/temperature-1", "first mistake", "wrong cause"),
                ("r1/temperature-1", "missed chance", "none"),
                ("trace unknown-trace", "first mistake", "coding slip"),
            ],
        )
        self.assertNotIn("user-of-langfuse", file.read_text("utf-8"))

    def test_a_label_that_langfuse_no_longer_shows_stays(self):
        self.start()
        file = self.folder / "labels.jsonl"
        self.add("solved", True, "a")
        labels.merge(file, labels.fetch_labels(self.make_api(), {}))
        self.fake.labels.clear()
        self.add("solved", False, "b")
        labels.merge(file, labels.fetch_labels(self.make_api(), {}))
        self.assertEqual(len(file.read_text("utf-8").splitlines()), 2)


class ApiTests(MonitorTest):
    def test_it_waits_and_tries_again(self):
        self.fake.plan += [Failure(status=503), Failure(status=429, headers={"Retry-After": "7"})]
        before = self.clock.now()
        self.assertEqual(self.make_api().project()["name"], "evals of the test")
        self.assertGreaterEqual(self.clock.now() - before, 8)

    def test_a_wrong_key_is_said_at_once_and_not_shown(self):
        with self.assertRaises(ApiError) as caught:
            self.make_api("sk-lf-wrong").project()
        self.assertIn("Is the key right", str(caught.exception))
        self.assertNotIn("sk-lf-wrong", str(caught.exception))
        self.assertEqual(len(self.fake.bodies), 1)

    def test_it_keeps_to_the_requests_per_minute(self):
        api, before = self.make_api(), self.clock.now()
        for _ in range(30):
            api.project()
        self.assertGreaterEqual(self.clock.now() - before, 60)


class UnitTests(MonitorTest):
    def test_the_estimate_is_what_is_really_used(self):
        write_whole_trial(self.runs)
        write_whole_trial(self.runs, number=2, held_back=True)
        TrialWriter(self.runs, number=3)  # has not ended
        folders = sorted(self.runs.glob("*/*"))
        found, unusable = units.count_folders(folders)
        self.assertEqual((len(found), unusable), (2, 1))
        total = sum(found.values(), units.Units())
        self.start().run_once()
        used = self.outbox.units(self.clock.month())
        self.assertEqual((total.traces, total.steps, total.scores), tuple(used.values()))
        self.assertEqual(total.steps, STEPS)

    def test_a_plan_is_compared_with_the_budget(self):
        self.assertEqual(units.estimate_plan(20, 3, [units.Units(1, 90, 9)]), 6000)
        self.assertIn("It fits", units.compare(6000))
        self.assertIn("NOT fit: only 4000", units.compare(6000, used=46_000))


class CommandLineTests(MonitorTest):
    def run_program(self, *arguments, keys=True, **env) -> tuple[int, str]:
        if keys:
            env |= {"LANGFUSE_PUBLIC_KEY": PUBLIC, "LANGFUSE_SECRET_KEY": SECRET}
            env["LANGFUSE_BASE_URL"] = self.fake.url
        output = io.StringIO()
        places = ["--state", str(self.folder / "cli"), "--runs-folder", str(self.runs)]
        with mock.patch.dict(os.environ, env), redirect_stdout(output), redirect_stderr(output):
            code = program.main([*arguments, *places])
        return code, output.getvalue()

    def test_check_shows_project_and_region_only(self):
        code, shown = self.run_program("--check")
        self.assertIn("evals of the test", shown)
        self.assertNotIn(SECRET, shown)
        self.assertIn(code, (0, 1))  # 1 if a key file is there that git does not ignore

    def test_missing_keys_say_what_to_write_where(self):
        clean = {name: "" for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")}
        with mock.patch.dict(os.environ, clean), self.assertRaises(SettingsError) as caught:
            load_keys(self.folder / ".env")
        for part in ("LANGFUSE_PUBLIC_KEY=pk-lf-", ".env", "Settings, API Keys"):
            self.assertIn(part, str(caught.exception))

    def test_keys_from_the_file(self):
        file = self.folder / ".env"
        file.write_text(f"LANGFUSE_PUBLIC_KEY={PUBLIC}\nLANGFUSE_SECRET_KEY='{SECRET}'\n", "utf-8")
        clean = {n: "" for n in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")}
        with mock.patch.dict(os.environ, clean):
            keys = load_keys(file)
        self.assertEqual((keys.secret, keys.region), (SECRET, "EU"))
        self.assertNotIn(SECRET, repr(keys))

    def test_swapped_keys_and_an_open_connection_are_refused(self):
        swapped = {"LANGFUSE_PUBLIC_KEY": SECRET, "LANGFUSE_SECRET_KEY": PUBLIC}
        plain = {"LANGFUSE_PUBLIC_KEY": PUBLIC, "LANGFUSE_SECRET_KEY": SECRET}
        plain["LANGFUSE_BASE_URL"] = "http://langfuse.example.com"
        for env in (swapped, plain):
            with mock.patch.dict(os.environ, env), self.assertRaises(SettingsError):
                load_keys(self.folder / "none")

    def test_once_then_status_then_estimate(self):
        write_whole_trial(self.runs)
        code, shown = self.run_program("--once")
        self.assertEqual(code, 0, shown)
        self.assertIn(f"{STEPS} steps", shown)
        code, shown = self.run_program("--status", keys=False)
        self.assertIn(f"{STEPS} done", shown)
        code, shown = self.run_program("--estimate", keys=False)
        self.assertIn("1 trials", shown)
        code, shown = self.run_program("--plan", "20", "3", keys=False)
        self.assertIn("20 tasks x 3 trials", shown)

    def test_setup(self):
        self.assertEqual(self.run_program("--setup")[0], 0)
        self.assertIn("Created: nothing", self.run_program("--setup")[1])

    def test_a_session_needs_a_project(self):
        traces = self.folder / "traces"
        traces.mkdir()
        for more in ([], ["--project", "otherproject"]):
            code, shown = self.run_program("--once", "--follow", str(traces), *more)
            self.assertEqual(code, 2)
            self.assertIn("Say it with --project", shown)

    def test_the_folder_of_all_projects_is_refused(self):
        shared = self.folder / "data" / "traces"
        shared.mkdir(parents=True)
        other = shared.parent / "sessions"  # it has to exist: only Windows does not look
        other.mkdir()
        with mock.patch("config.loader.get_data_dir", return_value=shared.parent):
            for folder in (shared, other / ".." / "traces"):
                code, shown = self.run_program(
                    "--once", "--follow", str(folder), "--project", "codingagent"
                )
                self.assertEqual(code, 2)
                self.assertIn("ALL your projects", shown)
                self.assertIn("data_dir", shown)
        self.assertEqual(self.fake.bodies, [])

    def test_follow_needs_a_folder(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            program.read_arguments(["--watch", "--follow", "--project", "codingagent"])

    def test_retry_refused(self):
        write_whole_trial(self.runs)
        self.fake.plan += [Failure(status=400, path="/api/public/scores") for _ in range(19)]
        self.assertEqual(self.run_program("--once")[0], 0)
        self.assertEqual(self.fake.scores, {})
        code, shown = self.run_program("--retry-refused")
        self.assertEqual((code, len(self.fake.scores)), (0, 10), shown)
        self.assertIn("10 refused entries are tried again", shown)
