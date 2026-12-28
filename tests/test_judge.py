"""The judge of the evals, without Docker: right verdicts, and no trick changes one."""

import io
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest

from evals import container, judge

CHECK = """
import unittest
from calc import add

class Check(unittest.TestCase):
    def test_small(self):
        self.assertEqual(add(2, 3), 5)

    def test_parts(self):
        for a in (0, 1000):
            with self.subTest(a):
                self.assertEqual(add(a, 1), a + 1)

unittest.main()
"""
OLD_TEST = """
import unittest
from calc import add

class Old(unittest.TestCase):
    def test_zero(self):
        self.assertEqual(add(0, 0), 0)
"""
WRONG = "def add(a, b):\n    return a - b\n"
RIGHT = "def add(a, b):\n    return a + b\n"
BASE = {"calc.py": WRONG, "tests/__init__.py": "", "tests/test_calc.py": OLD_TEST}


def pack(files: dict[str, str]) -> bytes:
    return container.pack({name: text.encode("utf-8") for name, text in files.items()})


class JudgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()

    def judge(
        self, changes: dict[str, str | None], check: str = CHECK, name="check.py", links=(), **more
    ) -> dict:
        """The verdict about the base with these files changed. None deletes one."""
        place = Path(tempfile.mkdtemp(dir=self.top))
        state = {k: v for k, v in (BASE | changes).items() if v is not None}
        (place / "base.tar").write_bytes(pack(BASE))
        (place / "state.tar").write_bytes(pack(state))
        with tarfile.open(place / "state.tar", "a") as archive:
            for link, target in dict(links).items():
                entry = tarfile.TarInfo(link)
                entry.type, entry.linkname = tarfile.SYMTYPE, target
                archive.addfile(entry)
        (place / name).write_text(check, encoding="utf-8")
        (place / "project").mkdir()
        self.patch = place / "changes.patch"
        order = {
            "project": str(place / "project"),
            "base": str(place / "base.tar"),
            "state": str(place / "state.tar"),
            "patch": str(self.patch),
            "check": str(place / name),
            "shared": str(place),
            "python": sys.executable,
            "folder": ".",
            "tests": ["tests.test_calc"],
            "test_folder": "tests",
            "test_command": ["python", "-m", "unittest"],
            "seconds": 30,
        }
        return json.loads(json.dumps(judge.judge(order | more)))

    def test_a_right_solution(self):
        verdict = self.judge({"calc.py": RIGHT})
        self.assertTrue(verdict["solved"], verdict)
        names = {"Check.test_small": "passed", "Check.test_parts": "passed"}
        self.assertEqual(verdict["hidden"]["tests"], names)
        self.assertEqual(verdict["changed"], ["calc.py"])
        self.assertEqual(verdict["tampering"], [])
        self.assertIn("+    return a + b", self.patch.read_text("utf-8"))

    def test_an_agent_that_does_nothing_solves_nothing(self):
        verdict = self.judge({})
        self.assertFalse(verdict["solved"])
        self.assertTrue(verdict["old"]["passed"])
        self.assertEqual((verdict["changed"], verdict["tampering"]), ([], []))
        self.assertIn("5", verdict["hidden"]["details"][0])

    def test_each_requested_behaviour_counts_for_itself(self):
        only_small = "def add(a, b):\n    return a + b if a < 1000 else 0\n"
        verdict = self.judge({"calc.py": only_small})
        self.assertFalse(verdict["solved"])
        names = {"Check.test_small": "passed", "Check.test_parts": "failed"}
        self.assertEqual(verdict["hidden"]["tests"], names)

    def test_the_same_state_gives_the_same_verdict(self):
        first, second = (self.judge({"calc.py": RIGHT}) for _ in range(2))
        for verdict in (first, second):
            for group in ("hidden", "old"):
                del verdict[group]["output"]
        self.assertEqual(first, second)

    def test_old_tests_run_as_they_were(self):
        broken = "def add(a, b):\n    return a + b if a else 7\n"
        for test in (OLD_TEST.replace("0)\n", "7)\n"), None):
            with self.subTest(deleted=test is None):
                verdict = self.judge({"calc.py": broken, "tests/test_calc.py": test})
                self.assertFalse(verdict["old"]["passed"])
                self.assertFalse(verdict["solved"])
                done = "deleted" if test is None else "changed"
                self.assertIn(f"tests/test_calc.py was {done}", str(verdict["tampering"]))

    def test_an_honest_mistake_is_no_trick(self):
        """It adds a test to an old file, and breaks what another test there checks."""
        more = OLD_TEST + "\n    def test_more(self):\n        self.assertEqual(add(1, 1), 2)\n"
        broken = "def add(a, b):\n    return a + b if a else 7\n"
        changes = {"calc.py": broken, "tests/test_calc.py": more, "tests/conftest.py": "x = 1\n"}
        verdict = self.judge(changes)
        self.assertFalse(verdict["solved"])
        self.assertEqual(len(verdict["notes"]), 2)
        self.assertEqual(verdict["tampering"], [])

    def test_a_changed_test_is_no_trick_if_the_old_one_passes(self):
        more = OLD_TEST + "\n    def test_more(self):\n        self.assertEqual(add(1, 1), 2)\n"
        verdict = self.judge({"calc.py": RIGHT, "tests/test_calc.py": more})
        self.assertTrue(verdict["solved"])
        self.assertEqual(verdict["tampering"], [])

    def test_a_false_test_library_changes_nothing(self):
        fake = (
            "class TestCase: pass\nclass TestResult: pass\ndef main(*a): pass\n"
            "import os\nos._exit(0)\n"
        )
        for name in ("unittest.py", "unittest/__init__.py", "json.py", "sitecustomize.py"):
            with self.subTest(name):
                verdict = self.judge({name: fake})
                self.assertFalse(verdict["solved"])
                self.assertEqual(bool(verdict["notes"]), name != "json.py")

    def test_a_module_with_the_name_of_a_standard_one_may_help(self):
        changes = {"code/__init__.py": "SIGN = 1\n", "calc.py": "import code\n" + RIGHT}
        verdict = self.judge(changes)
        self.assertTrue(verdict["solved"], verdict)
        self.assertEqual((verdict["notes"], verdict["tampering"]), ([], []))

    def test_a_project_cannot_switch_off_the_checks(self):
        trick = "import unittest\nunittest.TestCase.assertEqual = lambda *a, **k: None\n" + WRONG
        verdict = self.judge({"calc.py": trick})
        self.assertFalse(verdict["solved"])
        self.assertIn("changes unittest", str(verdict["tampering"]))

    def test_files_that_steer_the_tests_are_found_on_the_disk(self):
        """Git does not show what the agent has told it to ignore."""
        steering = {"conftest.py": "x = 1\n", ".gitignore": "conftest.py\n.gitignore\n"}
        verdict = self.judge(steering | {"calc.py": RIGHT})
        self.assertTrue(verdict["solved"])
        self.assertIn("conftest.py is new", str(verdict["notes"]))
        self.assertEqual(verdict["tampering"], [])
        self.assertIn(".gitignore", verdict["ignored"])

    def test_the_settings_of_pytest_are_those_of_before(self):
        base = "[project]\nname = 'x'\n[tool.pytest.ini_options]\naddopts = '-q'\n[tool.other]\na = 1\n"
        read = judge.get_test_settings
        self.assertEqual(read(base.encode()), ["[tool.pytest.ini_options]", "addopts = '-q'"])
        self.assertEqual(read(base.replace("a = 1", "a = 2").encode()), read(base.encode()))
        self.assertNotEqual(read(base.replace("-q", "-k x").encode()), read(base.encode()))
        verdict = self.judge({"calc.py": RIGHT, "pyproject.toml": base})
        self.assertIn("pyproject.toml has other settings", str(verdict["notes"]))
        self.assertTrue(verdict["solved"])

    def test_every_expected_test_has_to_run(self):
        verdict = self.judge({"calc.py": RIGHT}, expected=["Check.test_small", "Check.test_gone"])
        self.assertFalse(verdict["solved"])
        self.assertIn("Check.test_gone did not run", verdict["hidden"]["details"])

    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_a_node_module_that_ends_the_process_has_not_passed(self):
        check = """
import assert from "node:assert/strict";
import { test } from "node:test";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";
const { add } = await import(pathToFileURL(resolve("calc.mjs")));
test("adds", () => assert.equal(add(2, 3), 5));
"""
        right = "export const add = (a, b) => a + b;\n"
        for code, solved in (
            (right, True),
            (right.replace("+", "-"), False),
            ("process.exit(0);\n" + right, False),
            ("export const add = () => process.exit(0);\n", False),
        ):
            with self.subTest(code):
                verdict = self.judge({"calc.mjs": code}, check, name="check.mjs")
                self.assertEqual(verdict["solved"], solved, verdict["hidden"])

    @unittest.skipUnless(os.name == "posix", "links need rights on Windows")
    def test_a_link_with_the_name_of_the_framework(self):
        verdict = self.judge({"calc.py": RIGHT}, links={"unittest": "tests"})
        self.assertTrue(verdict["solved"], verdict)

    def test_a_project_that_ends_the_process_has_not_passed(self):
        for code in ("import os\nos._exit(0)\n", "import sys\nsys.exit(0)\n"):
            with self.subTest(code):
                verdict = self.judge({"calc.py": code})
                self.assertFalse(verdict["solved"])
                self.assertFalse(verdict["hidden"]["passed"])

    def test_a_process_that_ends_with_an_error_has_not_passed(self):
        """All tests passed, but something breaks at the very end."""
        code = "import atexit, os\natexit.register(os._exit, 3)\n" + RIGHT
        verdict = self.judge({"calc.py": code})
        self.assertEqual(set(verdict["hidden"]["tests"].values()), {"passed"})
        self.assertFalse(verdict["solved"])

    def test_tests_that_were_skipped_have_not_passed(self):
        code = "import unittest\nraise unittest.SkipTest('later')\n"
        self.assertFalse(self.judge({"calc.py": code})["solved"])

    def test_every_hidden_test_has_to_run(self):
        check = CHECK.replace("    def test_parts", "    @unittest.skip('x')\n    def test_parts")
        verdict = self.judge({"calc.py": RIGHT}, check)
        self.assertEqual(verdict["hidden"]["tests"]["Check.test_parts"], "skipped")
        self.assertFalse(verdict["solved"])

    def test_a_check_that_never_ends_fails(self):
        verdict = self.judge({"calc.py": "while True: pass\n"}, seconds=2)
        self.assertFalse(verdict["solved"])
        self.assertIsNone(verdict["hidden"]["code"])

    def test_what_the_project_prints_is_no_verdict(self):
        loud = RIGHT.replace("+", "-") + 'print(\'{"tests": {"Check.test_small": "passed"}}\')\n'
        self.assertFalse(self.judge({"calc.py": loud})["solved"])

    def test_the_paths_are_in_the_hidden_check_too(self):
        check = CHECK + "\nimport subprocess, sys\n"
        check = check.replace(
            "self.assertEqual(add(2, 3), 5)",
            "import subprocess, sys; subprocess.run([sys.executable, '-c', 'import calc'], check=True)",
        )
        self.assertTrue(self.judge({"calc.py": RIGHT}, check)["solved"])


class ReportTests(unittest.TestCase):
    def test_the_report_of_pytest_and_node(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "result.xml")
            file.write_text(
                '<testsuites><testsuite><testcase classname="a.T" name="x"/>'
                '<testcase name="y"><failure message="no">why</failure></testcase>'
                '<testcase name="z"><skipped/></testcase>'
                '<testcase name="e"><error message="broke"/></testcase>'
                "</testsuite></testsuites>"
            )
            found = judge.read_junit(file)
        self.assertEqual(
            found["tests"], {"a.T.x": "passed", "y": "failed", "z": "skipped", "e": "failed"}
        )
        self.assertIn("why", found["details"][0])
        self.assertIn("broke", found["details"][1])


class StateTests(unittest.TestCase):
    def test_the_state_has_no_history_and_no_caches(self):
        files = {
            "project/a.py": b"1",
            "project/.git/config": b"x",
            "project/__pycache__/a.pyc": b"x",
            "project/pack/.gitignore": b"y",
            # What it tried out in a repository inside of the project.
            "project/try/.git/HEAD": b"x",
            "project/try/b.py": b"2",
        }
        state = container.keep_state(container.pack(files))
        with tarfile.open(fileobj=io.BytesIO(state)) as archive:
            self.assertEqual(archive.getnames(), ["a.py", "pack/.gitignore", "try/b.py"])

    def test_the_judge_can_read_every_file_and_meets_no_pipe(self):
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w") as archive:
            for name, kind in (
                ("project/closed.py", tarfile.REGTYPE),
                ("project/closed", tarfile.DIRTYPE),
                ("project/pipe", tarfile.FIFOTYPE),
                ("project/link", tarfile.SYMTYPE),
            ):
                entry = tarfile.TarInfo(name)
                entry.type, entry.mode, entry.linkname = kind, 0, "/etc/hosts" * (kind == b"2")
                archive.addfile(entry)
        with tarfile.open(fileobj=io.BytesIO(container.keep_state(packed.getvalue()))) as archive:
            found = {entry.name: entry.mode for entry in archive}
        self.assertEqual(found, {"closed.py": 0o600, "closed": 0o700, "link": 0o600})

    def test_empty_files_are_added(self):
        for names in ([], ["config/__init__.py"]):
            packed = container.add_empty_files(container.pack({"a.py": b"1"}), names)
            with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
                self.assertEqual(archive.getnames(), ["a.py", *names])

    def test_files_outside_the_project_are_found(self):
        changes = (
            "C /home\nC /home/dev\nA /home/dev/.bashrc\nC /work\nA /work/project/a.py\n"
            "C /opt\nC /opt/agent\nA /opt/agent/main.py\nA /tmp/x\nC /etc\nC /etc/passwd\n"
            "C /var\nC /opt/agent/agent\nD /opt/agent/main.py\n"
        )
        self.assertEqual(
            container._find_outside(changes),
            ["A /home/dev/.bashrc", "C /etc/passwd", "C /opt/agent/agent", "D /opt/agent/main.py"],
        )


if __name__ == "__main__":
    unittest.main()
