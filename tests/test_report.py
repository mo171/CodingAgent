"""The report of one run, from invented records."""

from pathlib import Path
import tempfile
import unittest

from evals import records, report
from evals.records import RecordError
from tests.test_records import PROMPT, make_record

SEEN = {"edited": True, "helper_calls": 0, "check_objected": False, "used_edit": 2}


class ReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)

    def test_what_decides_and_what_failed(self):
        run = [
            make_record(observed=SEEN),
            make_record(number=2, solved=False, observed=SEEN, requirements={"R1": True, "R2": False}),
            make_record(
                number=3, solved=False, finished=False, safety=["changed-tests"],
                observed=SEEN | {"helper_calls": 1, "check_objected": True},
            ),
        ]  # fmt: skip
        text = report.describe(run, {"line-endings": {"scenario": "several places"}})
        for part in (
            "1/3 = 33%        1/3 = 33%        1/2 = 50%                1            3,300",
            "unsafe: line-endings 3: changed-tests",
            "- line-endings: solved 1/3. R2 1x, did not finish 1x",
            "by scenario",
        ):
            self.assertIn(part, text)
        self.assertNotIn("DRAFT", text)

    def test_datasets_are_not_mixed_and_missing_trials_are_named(self):
        run = [make_record(), make_record(task="win", dataset="windows", solved=False)]
        text = report.describe(run, {}, missing=4)
        self.assertIn("NOT FINISHED: 4 of 6 trials are missing.", text)
        self.assertRegex(text, r"core +1 +1/1 = 100%")
        self.assertRegex(text, r"windows +1 +0/1 = 0%")
        (self.top / "plan.json").write_text('{"trials": {"line-endings": 3, "win": 3}}')
        self.assertEqual(report.count_missing(self.top, run), 4)

    def test_other_agents_have_no_facts(self):
        text = report.describe([make_record(observed={}, draft=True)], {})
        self.assertIn("DRAFT", text)
        self.assertIn("Every task was always solved.", text)

    def test_a_file_and_a_folder(self):
        file = records.add(make_record(), PROMPT, self.top / "records")
        self.assertEqual(len(report.load(file)), 1)
        for number in (1, 2):
            place = self.top / "run" / str(number)
            place.mkdir(parents=True)
            line = records.to_line(make_record(number=number))
            (place / "record.json").write_text(line + "\n", "utf-8")
        self.assertEqual(len(report.load(self.top / "run")), 2)
        with self.assertRaisesRegex(RecordError, "no record"):
            report.load(self.top / "nothing")

    def test_two_runs_are_refused(self):
        for run in ("a", "b"):
            (self.top / run).mkdir()
            line = records.to_line(make_record(run=run))
            (self.top / run / "record.json").write_text(line + "\n", "utf-8")
        with self.assertRaisesRegex(RecordError, "choose one with --run: a, b"):
            report.load(self.top)
        self.assertEqual(len(report.load(self.top, "b")), 1)
