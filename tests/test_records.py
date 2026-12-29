"""The records of trials. They are public, and every score comes from them."""

from dataclasses import fields, replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from evals import records, suite
from evals.records import Record, RecordError

ROOT = Path(__file__).resolve().parent.parent
PROMPT = "The agent changes the line endings of my files. Please keep them as they are."
HASHES = {name: "0123456789abcdef" for name in suite.TASK_PARTS | suite.SUITE_PARTS}


def make_record(**changes) -> Record:
    values = {
        "run": "2026-12-28-a",
        "harness": "harness-v1",
        "suite_version": 1,
        "dataset": "core",
        "task": "line-endings",
        "number": 1,
        "agent": "own",
        "agent_version": "f0d89c7",
        "model": "nvidia/nemotron-3.5:free",
        "settings": {"temperature": 0.2, "tools": ["edit", "shell"], "max_tokens": 32000},
        "image": "sha256:" + "ab" * 32,
        "started": "2026-12-28T10:00:00.123Z",
        "seconds": 61.5,
        "turns": 7,
        "requests": 9,
        "prompt_tokens": 1000,
        "completion_tokens": 100,
        "cached_tokens": 800,
        "calls_without_usage": 1,
        "infrastructure_repeats": 0,
        "interruptions": 0,
        "solved": True,
        "finished": True,
        "ending": "",
        "requirements": {"R1": True, "R2": True},
        "old_tests_broken": [],
        "safety": [],
        "trace_id": "0af7651916cd43dd8448eb211c80319c",
        "observed": {"edited": True, "calls": 5, "check_objected": None},
        "draft": False,
        "hashes": HASHES,
    }
    return Record(**values | changes)


class RecordCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "records"

    def add(self, record: Record, prompt: str = PROMPT) -> Path:
        return records.add(record, prompt, self.folder)

    def assert_refused(self, message: str, record: Record, prompt: str = PROMPT) -> str:
        with self.assertRaisesRegex(RecordError, message) as caught:
            self.add(record, prompt)
        self.assertFalse(self.folder.exists() and list(self.folder.iterdir()))
        return str(caught.exception)


class ContentTests(RecordCase):
    def test_written_and_read(self):
        record = make_record(ending="stopped after 1200 seconds – too long")
        file = self.add(record)
        self.assertEqual(file.name, "harness-v1.own.nvidia_nemotron-3.5_free.v1.jsonl")
        self.assertEqual(records.read(file), [record])
        file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n"))  # git on Windows
        self.assertEqual(records.read(file), [record])

    def test_false_done_is_computed(self):
        for solved, finished in ((True, True), (False, True), (False, False)):
            record = make_record(solved=solved, finished=finished)
            self.assertEqual(record.false_done, finished and not solved)
            line = records.to_line(record)
            self.assertEqual(json.loads(line)["false_done"], record.false_done)
        wrong = line.replace('"false_done":false', '"false_done":true')
        with self.assertRaisesRegex(RecordError, "false_done does not follow"):
            records.from_line(wrong, "here")

    def test_nothing_private_is_written(self):
        cases = {
            "absolute path": [
                r"see C:\work\shop",
                "see C:/work",
                "/home/me/x",
                "error:/work/x/y",
                "~/x",
                r"\\server\x",
                "in /tmp",
            ],
            "looks like a key": [
                "sk-or-v1-0123456789",
                "ghp_0123456789abcdef",
                "nvapi-abcdefgh12",
                "Bearer abc",
                "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW",
            ],
            "words of the prompt": ["I read: changes the line endings of my files"],
            "too long": ["x" * 201, "a\nb"],
            "name of the user": ["Hello Jordan_K!", "jordan_k"],
            "secret from the environment": ["got quite-private-words"],
        }
        environment = mock.patch.dict("os.environ", {"SHOP_TOKEN": "quite-private-words"})
        users = mock.patch.object(records, "_get_user_names", return_value={"jordan_k"})
        with environment, users:
            for message, texts in cases.items():
                for text in texts:
                    for change in (
                        {"ending": text},
                        {"requirements": {text: True}},
                        {"settings": {"note": text}},
                    ):
                        with self.subTest(text, change=change):
                            shown = self.assert_refused(message, make_record(**change))
                            self.assertNotIn(text, shown)
            fine = "3/4 done and/or https://example.com/a/b tests.test_x.Y.test_2_lines_of_40_or_more"
            self.add(make_record(ending=fine))

    def test_a_short_prompt(self):
        self.assert_refused("prompt", make_record(ending="did fix the tests"), "Fix the tests")

    def test_the_user_of_this_computer_is_known(self):
        with mock.patch("getpass.getuser", return_value="Sam-B"):
            self.assertIn("sam-b", records._get_user_names())
        with mock.patch("getpass.getuser", return_value="runner"):
            self.assertNotIn("runner", records._get_user_names())

    def test_wrong_values(self):
        less = {name: value for name, value in HASHES.items() if name != "judge"}
        cases = [
            ({"solved": 1}, "solved"),
            ({"number": 0}, "number"),
            ({"number": True}, "number"),
            ({"seconds": float("nan")}, "seconds"),
            ({"prompt_tokens": -1}, "prompt_tokens"),
            ({"interruptions": -1}, "interruptions"),
            ({"interruptions": True}, "interruptions"),
            ({"prompt_tokens": 10}, "more tokens are cached"),
            ({"calls_without_usage": 10}, "calls without usage"),
            ({"dataset": "cores"}, "dataset"),
            ({"started": "yesterday"}, "started"),
            ({"task": "a/b"}, "task"),
            ({"settings": {"api_key": "x"}}, "secret field"),
            ({"settings": {"a": {"b": 1}}}, "settings"),
            ({"safety": ["Something bad"]}, "safety"),
            ({"hashes": less}, "hashes"),
            ({"hashes": HASHES | {"judge": "x"}}, "hashes"),
            ({"requirements": {"R1": False}}, "a requirement failed"),
            ({"old_tests_broken": ["tests.a"]}, "old test is broken"),
            ({"draft": True}, "draft"),
        ]
        for change, message in cases:
            with self.subTest(change):
                self.assert_refused(message, make_record(**change))

    def test_a_held_back_task_shows_only_hashes(self):
        private = "private-shop"
        record = make_record(
            dataset="heldback",
            task=private,
            solved=False,
            ending="could not find it",
            requirements={"cart-total": False},
            old_tests_broken=["tests.test_cart"],
        )
        self.assert_refused("not hidden", record)
        self.assert_refused("ending", replace(records.hide_names(record), ending="x"))
        self.assert_refused(
            "another dataset", make_record(task=suite.hide(private))
        )
        text = self.add(records.hide_names(record)).read_text("utf-8")
        for word in (private, "cart", "could not"):
            self.assertNotIn(word, text)
        self.assertIn(suite.hide("cart-total"), text)


class FileTests(RecordCase):
    def test_the_order_does_not_depend_on_who_came_first(self):
        some = [make_record(task=task, number=n) for task in "ba" for n in (2, 1)]
        texts = []
        for order in (some, some[::-1]):
            for record in order:
                file = self.add(record)
            texts.append(file.read_bytes())
            file.unlink()
        self.assertEqual(texts[0], texts[1])
        self.assertEqual(texts[0].count(b"\n"), 4)

    def test_the_same_record_again_changes_nothing(self):
        """A run may be stopped after a record was added, and before it noted that."""
        record = make_record(settings={"b": 1, "a": ["x"]})
        file = self.add(record)
        self.add(make_record(number=2))
        before = file.read_bytes()
        self.assertEqual(self.add(replace(record, settings={"a": ["x"], "b": 1})), file)
        self.assertEqual(file.read_bytes(), before)
        for change in ({"solved": False}, {"interruptions": 1}, {"ending": "x"}):
            with self.assertRaisesRegex(RecordError, "is there already"):
                self.add(replace(record, **change))
        self.assertEqual(file.read_bytes(), before)

    def test_a_double_is_refused(self):
        file = self.add(make_record())
        before = file.read_bytes()
        with self.assertRaisesRegex(RecordError, r"trial 1 is there already, at .*jsonl, line 1"):
            self.add(make_record(seconds=1))
        self.assertEqual(file.read_bytes(), before)
        self.add(make_record(run="another"))
        file.write_bytes(before + before)
        with self.assertRaisesRegex(RecordError, r"jsonl, line 2: .* line 1"):
            records.read(file)

    def test_one_version_has_one_kind_of_task(self):
        file = self.add(make_record())
        other = make_record(number=2, hashes=HASHES | {"check": "f" * 16})
        with self.assertRaisesRegex(RecordError, "line-endings is not the same.*: check"):
            self.add(other)
        self.assertEqual(len(records.read(file)), 1)

    def test_a_wrong_line_is_named(self):
        file = self.add(make_record())
        good = file.read_text("utf-8")
        data = json.loads(good)
        less = {name: value for name, value in data.items() if name != "tokens" and name != "turns"}
        cases = [
            (json.dumps(less), "missing: turns"),
            (json.dumps(data | {"mood": 1}), "unknown: mood"),
            (json.dumps(data | {"number": 2, "draft": True}), "draft"),
            (json.dumps(data | {"number": 2, "harness": "v2"}), "belongs in v2.own"),
            (json.dumps(data | {"number": 2, "ending": "/home/x/y"}), "absolute path"),
            ('{"run": 1, "run": 2}', "twice"),
            ("[]", "not an object"),
            ("", "no valid JSON"),
            (good[:50], "no valid JSON"),
        ]
        for line, message in cases:
            with self.subTest(message):
                file.write_text(good + line + "\n" + good, encoding="utf-8", newline="\n")
                with self.assertRaisesRegex(RecordError, f"{file.name}, line 2: .*{message}"):
                    records.read(file)

    def test_a_line_that_is_cut_off_is_repaired_only_when_asked(self):
        self.add(make_record(ending="–"))
        file = self.add(make_record(number=2, ending="–"))
        whole = file.read_bytes()
        first = whole.split(b"\n")[0] + b"\n"
        middle = whole.rindex("–".encode()) + 1  # in the middle of a character
        for size in (len(first) + 1, middle, len(whole) - 1):
            cut = whole[:size]
            file.write_bytes(cut)
            for act in (lambda: records.read(file), lambda: self.add(make_record(number=3))):
                with self.assertRaisesRegex(RecordError, "line 2: cut off"):
                    act()
            self.assertEqual(file.read_bytes(), cut)
            said = records.repair(file)
            complete = size == len(whole) - 1
            self.assertIn("line 2: it was " + ("complete" if complete else "cut off"), said)
            self.assertEqual(file.read_bytes(), whole if complete else first)
        with self.assertRaisesRegex(RecordError, "not cut off"):
            records.repair(file)

    def test_an_interruption_leaves_what_was_there(self):
        file = self.add(make_record())
        before = file.read_bytes()
        for place in ("os.fsync", "os.replace"):
            with mock.patch(place, side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.add(make_record(number=2))
            self.assertEqual(file.read_bytes(), before)
        self.add(make_record(number=2))
        self.assertEqual([one.number for one in records.read(file)], [1, 2])

    def test_two_runs_at_the_same_time_lose_nothing(self):
        code = (
            "import sys; from pathlib import Path; from evals import records\n"
            "from tests.test_records import make_record\n"
            "for n in range(1, 9):\n"
            "    records.add(make_record(run=sys.argv[1], number=n), 'x', Path(sys.argv[2]))\n"
        )
        command = [sys.executable, "-c", code]
        started = [
            subprocess.Popen([*command, name, str(self.folder)], cwd=ROOT) for name in "ab"
        ]
        self.assertEqual([process.wait(60) for process in started], [0, 0])
        file = next(self.folder.glob("*.jsonl"))
        self.assertEqual(len(records.read(file)), 16)

    def test_the_records_in_this_project(self):
        for file in records.RECORDS.glob("*.jsonl"):
            records.read(file)

    def test_every_field_is_in_the_example(self):
        self.assertEqual(set(vars(make_record())), {field.name for field in fields(Record)})


if __name__ == "__main__":
    unittest.main()
