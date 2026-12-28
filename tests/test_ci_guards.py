"""The guards in ci/, each with a small invented example. A guard that cannot fail is none."""

from collections import Counter
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from unittest import mock

import yaml

from ci import base, check_evals, copies, find_secrets, findings, numbers, parser_coverage, run_tests
from ci.findings import Finding
from ci.run_tests import Part

ROOT = Path(__file__).resolve().parent.parent


class GuardTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.numbers = self.root / "numbers.json"

    def write(self, name: str, text: str) -> None:
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(textwrap.dedent(text), encoding="utf-8")

    def git(self, *arguments: str) -> str:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        return subprocess.run(
            ["git", *who, *arguments], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--no-verify", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def printed(self, function, *arguments):
        output = io.StringIO()
        with redirect_stdout(output):
            result = function(*arguments)
        return result, output.getvalue()


class SplitRunnerTests(GuardTestCase):
    def add_tests(self, body: str, name: str = "tests/test_x.py") -> list[str]:
        self.write("tests/__init__.py", "")
        self.write(name, "import os, unittest\nclass T(unittest.TestCase):\n"
                   + textwrap.indent(textwrap.dedent(body), "    "))
        return run_tests.list_tests(self.root)

    def run_split(self, tests: list[str], parts: list[Part] | None = None):
        parts = run_tests.split(tests) if parts is None else parts
        return self.printed(run_tests.run_all, tests, parts, self.root, 2)

    def test_every_test_runs_once(self):
        self.add_tests("def test_a(self): pass\ndef test_b(self): pass")
        tests = self.add_tests("def test_c(self): pass", "tests/test_background.py")
        good, output = self.run_split(tests)
        self.assertTrue(good, output)
        self.assertIn("3 of 3 tests in 2 parts, 0 failed, 0 skipped", output)

    def test_a_slow_module_is_one_part_per_test_and_comes_first(self):
        tests = [f"tests.test_{m}.T.test_{n}" for m in ("run", "background") for n in "ab"]
        names = [part.name for part in run_tests.split(tests)]
        self.assertEqual(names, [*tests[2:], "tests.test_run"])

    def test_a_test_that_is_in_no_part_is_noticed(self):
        tests = self.add_tests("def test_a(self): pass\ndef test_b(self): pass")
        good, output = self.run_split(tests, [Part("some", tests[:1])])
        self.assertFalse(good)
        self.assertIn("NOT AS LISTED tests.test_x.T.test_b: ran 0 times, not 1", output)

    def test_a_test_that_ran_twice_is_noticed(self):
        tests = self.add_tests("def test_a(self): pass")
        good, output = self.run_split(tests, [Part("one", tests), Part("two", tests)])
        self.assertFalse(good)
        self.assertIn("tests.test_x.T.test_a: ran 2 times, not 1", output)

    def test_a_process_that_ends_early_with_code_0_is_noticed(self):
        tests = self.add_tests("def test_a(self): os._exit(0)\ndef test_b(self): pass")
        good, output = self.run_split(tests)
        self.assertFalse(good)
        self.assertIn("FAILED tests.test_x.T.test_a: did not end", output)
        self.assertIn("NOT AS LISTED tests.test_x.T.test_b", output)

    def test_a_process_that_hangs_is_stopped(self):
        tests = self.add_tests("def test_a(self):\n    import time; time.sleep(60)")
        part = run_tests.run_part(Part("slow", tests), self.root, seconds=3)
        self.assertEqual(part.problems, ["stopped after 3 seconds"])
        self.assertEqual(part.failed, tests)

    def test_every_kind_of_failure_is_a_failure(self):
        bodies = {
            "failed": "def test_a(self): self.fail('no')",
            "error": "def test_a(self): raise OSError",
            "failed ": "def test_a(self):\n    with self.subTest(1): self.fail('no')",
            "unexpected success": "@unittest.expectedFailure\ndef test_a(self): pass",
        }
        for how, body in bodies.items():
            with self.subTest(body):
                good, output = self.run_split(self.add_tests(body))
                self.assertFalse(good)
                self.assertIn(f"FAILED tests.test_x.T.test_a: {how.strip()}", output)

    def test_a_class_that_cannot_start_is_a_failure(self):
        good, output = self.run_split(self.add_tests(
            "@classmethod\ndef setUpClass(cls): raise OSError\ndef test_a(self): pass"
        ))
        self.assertFalse(good)
        self.assertIn("NOT AS LISTED tests.test_x.T.test_a: ran 0 times", output)

    def test_a_module_that_cannot_be_loaded_is_a_failure(self):
        with self.assertRaises(SystemExit) as caught:
            self.add_tests("import nothing_of_that_name")
        self.assertIn("nothing_of_that_name", str(caught.exception))

    def test_skipped_tests_are_reported_with_the_reason(self):
        tests = self.add_tests("@unittest.skip('needs a moon')\ndef test_a(self): pass")
        good, output = self.run_split(tests)
        self.assertTrue(good)
        self.assertIn("1 skipped: needs a moon", output)
        strict = (tests, run_tests.split(tests), self.root, 2, False)
        self.assertFalse(self.printed(run_tests.run_all, *strict)[0])

    def test_no_tests_are_no_success(self):
        self.assertFalse(self.run_split([])[0])

    def test_a_test_that_fails_only_sometimes_is_named(self):
        tests = self.add_tests("""
            def test_good(self): pass
            def test_moody(self):
                there = os.path.exists("seen")
                open("seen", "w").close()
                self.assertFalse(there)
            def test_bad(self): self.fail()
        """)
        good, output = self.printed(run_tests.repeat, tests, 2, self.root, 2)
        self.assertFalse(good)
        self.assertIn("UNSTABLE tests.test_x.T.test_moody: failed in 1 of 2 runs", output)
        self.assertIn("ALWAYS FAILS tests.test_x.T.test_bad: failed in 2 of 2 runs", output)
        self.assertNotIn("test_good: failed", output)

    def test_a_seed_repeats_the_order_and_names_a_test_that_depends_on_it(self):
        tests = self.add_tests("""
            seen = []
            def test_a(self): self.seen.append(1)
            def test_b(self): self.assertFalse(self.seen)
            def test_c(self): pass
        """)
        orders, results = [], {}
        real = run_tests.run_part

        def remember(part, *arguments):
            if len(part.wanted) > 1:
                orders.append(part.wanted)
            return real(part, *arguments)

        with mock.patch.object(run_tests, "run_part", remember):
            for seed in (1, 1, 2, 3, 4):
                results[seed] = self.printed(run_tests.shuffle, tests, seed, self.root)
        self.assertEqual(orders[0], orders[1])
        self.assertGreater(len(set(map(tuple, orders))), 1)
        for order, (good, output) in zip(orders[1:], results.values(), strict=True):
            self.assertEqual(good, order.index(tests[1]) < order.index(tests[0]))
            if not good:
                self.assertIn("test_b: passes alone: it depends on the order or on the load", output)


class FindingTests(GuardTestCase):
    KNOWN = Finding("agent/run.py", 3, "ruff:B905", "zip without strict")

    def check(self, *found: Finding, update=False):
        good, lines = findings.check(list(found), update, file=self.numbers)
        return good, "\n".join(lines)

    def setUp(self):
        super().setUp()
        self.assertFalse(self.check(self.KNOWN)[0], "without numbers it must not pass")
        self.assertTrue(self.check(self.KNOWN, update=True)[0])

    def test_a_known_finding_may_move(self):
        moved = Finding("agent/run.py", 90, "ruff:B905", "zip without strict")
        self.assertTrue(self.check(moved)[0])

    def test_a_new_finding_fails_with_file_line_and_rule(self):
        new = Finding("agent/plan.py", 7, "mypy:arg-type", "wrong type")
        for update in (False, True):
            good, text = self.check(self.KNOWN, new, update=update)
            self.assertFalse(good)
            self.assertIn("agent/plan.py:7: mypy:arg-type wrong type", text)
        self.assertEqual(numbers.read("findings", self.numbers), {"agent/run.py ruff:B905": 1})

    def test_a_second_one_of_the_same_kind_names_both(self):
        second = Finding("agent/run.py", 8, "ruff:B905", "zip without strict")
        good, text = self.check(self.KNOWN, second)
        self.assertFalse(good)
        self.assertIn("agent/run.py:3", text)
        self.assertIn("agent/run.py:8", text)

    def test_a_repaired_finding_asks_for_the_update(self):
        good, text = self.check()
        self.assertFalse(good)
        self.assertIn("python -m ci.findings --update", text)
        self.assertTrue(self.check(update=True)[0])
        self.assertTrue(self.check()[0])
        self.assertFalse(self.check(self.KNOWN)[0], "it must not come back")

    def test_a_comment_that_hides_a_finding_is_one_itself(self):
        source = (
            "import os  # noqa: F401\n"
            "x = f()  # type: ignore[arg-type]\n"
            "# mypy: ignore-errors\n"
            "# ruff: noqa\n"
            "y = 1  # pragma: no cover\n"
            "text = '# noqa'  # the type is ignored\n"
        )
        found = [(f.line, f.rule) for f in findings.find_hiding(source, "a.py")]
        self.assertEqual(found, [
            (1, "hidden:noqa"), (2, "hidden:type-ignore"), (3, "hidden:mypy"),
            (4, "hidden:noqa"), (5, "hidden:no-cover"),
        ])
        self.assertEqual(len(findings.find_hiding("def f(:  # noqa\n  (", "a.py")), 1)

    def test_other_settings_need_a_reason(self):
        old = findings.hash_settings("[tool.ruff]\nignore = []", "ruff==1 \\\n")
        self.assertEqual(old, findings.hash_settings("[tool.ruff]\nignore = [] # x", "ruff==1 \\\n"))
        new = findings.hash_settings("[tool.ruff]\nignore = ['F']", "ruff==1 \\\n")
        self.assertNotEqual(old, findings.hash_settings("[tool.ruff]\nignore = []", "ruff==2 \\\n"))
        self.numbers.unlink()

        def settings(*arguments):
            return findings.check_settings(*arguments, file=self.numbers)

        self.assertTrue(settings(old, None, False), "nothing is committed yet")
        self.assertEqual(settings(old, None, True), [])
        self.assertTrue(self.check(self.KNOWN, update=True)[0])
        self.assertEqual(settings(old, None, False), [])
        for why, update in ((None, True), (" ", True), ("a reason", False)):
            self.assertIn("--why", settings(new, why, update)[0])
        self.assertEqual(settings(new, "F is noise", True), [])
        self.assertEqual(numbers.read("settings", self.numbers)["why"], "F is noise")
        self.assertIsNone(numbers.read("findings", self.numbers), "they start anew")

    def test_a_package_that_nobody_thought_of_is_checked(self):
        asked = []
        names = ["new_package/a.py", "tests/test_a.py", "main.py"]
        done = subprocess.CompletedProcess([], 0, "", "")
        with (
            mock.patch.object(findings, "list_files", lambda *_: names),
            mock.patch.object(findings, "_run", lambda _, given: asked.extend(given) or done),
        ):
            findings.run_mypy("linux")
        self.assertEqual(asked[asked.index("--") + 1:], ["new_package/a.py", "main.py"])

    def test_what_the_tools_print_is_understood(self):
        line = "agent\\run.py:12: error: Bad [thing]  [arg-type]\nagent\\run.py:12: note: see\n"
        self.assertEqual(
            findings.read_mypy(line * 2),
            [Finding("agent/run.py", 12, "mypy:arg-type", "Bad [thing]")],
        )
        item = {"filename": str(ROOT / "a.py"), "location": {"row": 4}, "code": None, "message": "m"}
        self.assertEqual(
            findings.read_ruff(json.dumps([item])), [Finding("a.py", 4, "ruff:syntax", "m")]
        )

    def test_a_tool_that_did_not_work_is_no_clean_result(self):
        with self.assertRaises(findings.ToolFailed):
            findings.read_mypy("x.py:1: error: something without a rule")
        with self.assertRaises(findings.ToolFailed):
            findings._run("ruff_is_not_installed", [])


BLOCK = """
    first = load(name)
    second = clean(first)
    if second:
        report(second)
"""


class CopyTests(GuardTestCase):
    def find(self, **sources: str):
        return [
            [str(place) for place in block]
            for block in copies.find_copies({f"{k}.py": v for k, v in sources.items()})
        ]

    def test_every_place_of_a_copied_block_is_named(self):
        self.assertEqual(
            self.find(
                a=f"def f(name):{BLOCK}",
                b=f"def g(name):\n    start()\n{BLOCK}    end()\n",
                c=f"x = 1\nfor name in x:{BLOCK}def h():{BLOCK}",
            ),
            [["a.py:2-5", "b.py:4-7", "c.py:3-6", "c.py:8-11"]],
        )

    def test_the_longest_block_is_reported_once(self):
        whole = f"def f(name):{BLOCK}    return first\n"
        self.assertEqual(self.find(a=whole, b=whole), [["a.py:1-6", "b.py:1-6"]])

    def test_spaces_and_comments_do_not_hide_a_copy(self):
        other = BLOCK.replace("load(name)", "load( name )  # again")
        self.assertEqual(len(self.find(a=f"def f():{BLOCK}", b=f"def g():{other}")), 1)

    def test_what_is_no_copy(self):
        imports = "import a\nimport b\nimport c\nimport d\nfrom e import f\n"
        renamed = BLOCK.replace("first", "one")
        short = "x = 1\ny = 2\nz = 3\n"
        self.assertEqual(self.find(a=imports, b=imports), [])
        self.assertEqual(self.find(a=f"def f():{BLOCK}", b=f"def g():{renamed}"), [])
        self.assertEqual(self.find(a=short, b=short), [])

    def test_a_new_copy_fails_and_a_removed_one_asks_for_the_update(self):
        def check(update=False, **sources):
            found = copies.find_copies({f"{k}.py": v for k, v in sources.items()})
            good, lines = copies.check(found, update, file=self.numbers)
            return good, "\n".join(lines)

        code = f"def f(name):{BLOCK}"
        self.assertTrue(check(update=True, a=code, b=code)[0])
        # As many blocks as before, but not the same ones.
        good, text = check(a=code, c=code)
        self.assertFalse(good)
        self.assertIn("NEW c.py", text)
        self.assertIn("a.py:2-5, c.py:2-5", text.replace("1-5", "2-5"))
        # A third copy, in another file or next to a known one.
        for more in ({"c": code}, {"b": code + code.replace("f(", "g(")}):
            good, text = check(**({"a": code, "b": code} | more))
            self.assertFalse(good)
            self.assertIn(f"NEW {[*more][0]}.py", text)
        good, text = check(a=code)
        self.assertFalse(good)
        self.assertIn("python -m ci.copies --update", text)


# Put together here, so that this file holds nothing that looks like a key.
FAKE_KEYS = {
    "NVIDIA key": "nvapi-" + "Zq3" * 12,
    "Langfuse secret key": "sk-lf-" + "1a2b3c4d-" * 3,
    "Langfuse public key": "pk-lf-" + "1a2b3c4d-" * 3,
    "OpenAI or similar key": "sk-" + "Ab1" * 10,
    "GitHub token": "ghp_" + "Ab1" * 12,
    "GitHub fine-grained token": "github_pat_" + "Ab1" * 12,
    "AWS key": "AKIA" + "ABCD1234" * 2,
    "private key": "-----BEGIN RSA " + "PRIVATE KEY-----",
}


class SecretTests(GuardTestCase):
    def test_a_planted_key_is_found_and_not_printed(self):
        self.git("init", "-q")
        for number, key in enumerate(FAKE_KEYS.values()):
            self.write(f"{number}.txt", f"hello\nx = '{key}'\n")
        found = find_secrets.scan_files(self.root)
        self.assertEqual({one.kind for one in found}, set(FAKE_KEYS))
        shown = "\n".join(map(str, found))
        self.assertIn("0.txt:2: NVIDIA key", shown)
        for key in FAKE_KEYS.values():
            self.assertNotIn(key[6:20], shown)

    def test_a_random_value_with_a_telling_name(self):
        value = "k7Gf2pQ9" + "xV4mT8wZ" + "b3Nc6Rj5"
        for line in (f'API_KEY={value}', f'"client_secret": "{value}"', f"password = '{value}'"):
            with self.subTest(line.replace(value, "...")):
                self.assertEqual(len(find_secrets.scan_line(line, "x")), 1)
        for line in (
            f"checksum = '{value}'",
            "key: tiktoken-cl100k_base-linux-x86_64",
            "api_key = os.environ.get('SOME_API_KEY')",
            'max_tokens = "a-long-name-without-any-number"',
            "token_count = conversation.total_usage.prompt_tokens",
        ):
            with self.subTest(line.replace(value, "...")):
                self.assertEqual(find_secrets.scan_line(line, "x"), [])

    def test_an_allowed_key_is_allowed_and_another_one_is_not(self):
        self.git("init", "-q")
        self.write("a.txt", FAKE_KEYS["NVIDIA key"])
        [found] = find_secrets.scan_files(self.root)
        allowed = {found.hash: "invented"}
        self.write("a.txt", FAKE_KEYS["NVIDIA key"] + "1")
        [other] = find_secrets.scan_files(self.root)
        self.assertNotIn(other.hash, allowed)

    def test_a_private_key_is_allowed_only_in_its_file(self):
        header = FAKE_KEYS["private key"]
        [(_, here)], [(_, there)] = (find_secrets.scan_line(header, name) for name in "ab")
        self.assertNotEqual(here, there)

    def test_an_allowed_key_needs_a_reason(self):
        self.write("allowed.json", '{"abc": " "}')
        with self.assertRaises(SystemExit):
            find_secrets.read_allowed(self.root / "allowed.json")

    def test_a_key_that_was_removed_is_still_in_the_history(self):
        self.git("init", "-q")
        self.write("a.txt", f"one\n{FAKE_KEYS['GitHub token']}\n")
        first = self.commit("add")
        self.write("a.txt", "one\n")
        self.commit("remove")
        self.assertEqual(find_secrets.scan_files(self.root), [])
        [found] = find_secrets.scan_history(self.root)
        self.assertEqual(found.kind, "GitHub token")
        self.assertRegex(found.place, rf"^{first[:7]}\w* a\.txt:2$")

    def test_ignored_files_are_not_read(self):
        self.git("init", "-q")
        self.write(".gitignore", "private.txt\n")
        self.write("private.txt", FAKE_KEYS["NVIDIA key"])
        self.assertEqual(find_secrets.scan_files(self.root), [])


class CoverageTests(GuardTestCase):
    def test_below_the_floor_fails_and_above_it_may_rise(self):
        check = parser_coverage.check
        self.assertTrue(check({"a.py": 90.4}, {"a.py": 90})[0])
        self.assertFalse(check({"a.py": 89.9}, {"a.py": 90})[0])
        good, lines = check({"a.py": 95.0}, {"a.py": 90})
        self.assertTrue(good)
        self.assertIn("python -m ci.parser_coverage --raise", lines[-1])

    def test_a_file_without_a_floor_or_without_a_test_fails(self):
        self.assertFalse(parser_coverage.check({"a.py": 90.0}, {})[0])
        self.assertEqual(set(parser_coverage.get_percent({}).values()), {0.0})

    def test_raising_never_lowers(self):
        raised = parser_coverage.raise_floors({"a.py": 50.9, "b.py": 99.99}, {"a.py": 80})
        self.assertEqual(raised, {"a.py": 80, "b.py": 99})

    def test_every_measured_file_exists_and_has_a_floor(self):
        for file in parser_coverage.FILES:
            self.assertTrue((ROOT / file).is_file(), file)
        self.assertEqual(set(numbers.read("coverage")), set(parser_coverage.FILES))


class WorseTests(GuardTestCase):
    def test_numbers_that_were_edited_by_hand(self):
        old = {
            "findings": {"a.py ruff:F401": 2, "a.py mypy:misc": 1},
            "copies": {"a.py": 1, "b.py": 1},
            "coverage": {"main.py": 80},
        }
        self.assertEqual(numbers.find_worse(old, old), [])
        renamed = old | {"findings": {"new.py ruff:F401": 2, "a.py mypy:misc": 1}}
        self.assertEqual(numbers.find_worse(old, renamed), [])
        for change in (
            {"findings": {"a.py ruff:F401": 3}},
            {"findings": {"a.py ruff:F401": 1, "a.py mypy:misc": 2}},
            {"copies": {"a.py": 1, "b.py": 1, "c.py": 1}},
            {"coverage": {"main.py": 79}},
            {"coverage": {}},
        ):
            with self.subTest(change):
                self.assertEqual(len(numbers.find_worse(old, old | change)), 1)


    def test_other_settings_are_worse_without_a_new_reason(self):
        def version(name, why, count):
            settings = {"hash": name, "why": why}
            return {"settings": settings, "findings": {"a.py ruff:F401": count}}

        old = version("1", "start", 2)
        self.assertEqual(len(numbers.find_worse(old, version("2", "start", 0))), 1)
        self.assertEqual(len(numbers.find_worse(old, version("2", " ", 0))), 1)
        self.assertEqual(len(numbers.find_worse(old, {"findings": {}})), 1)
        self.assertEqual(numbers.find_worse(old, version("2", "a new rule", 9)), [])

    def test_a_bad_commit_on_main_is_not_the_measure(self):
        self.git("init", "-q", "-b", "main")
        self.commit("no numbers")
        self.assertIsNone(numbers.read_base("HEAD", self.root))
        good = {"findings": {"a.py ruff:F401": 1}, "copies": {}, "coverage": {"main.py": 90}}
        bad = {"findings": {"a.py ruff:F401": 5}, "copies": {"b.py": 2}, "coverage": {}}
        for version in (good, bad):
            self.write("ci/numbers.json", json.dumps(version))
            self.commit("numbers")
        best = numbers.read_base("HEAD", self.root)
        self.assertEqual(len(numbers.find_worse(best, bad)), 3)
        self.assertEqual(numbers.find_worse(best, good), [])
        (self.root / "ci" / "numbers.json").unlink()
        self.commit("gone")
        self.assertEqual(numbers.read_base("HEAD", self.root), best)


class BaseTests(GuardTestCase):
    def test_where_a_change_started(self):
        self.git("init", "-q", "-b", "main")
        first, second, third = (self.commit(n) for n in "123")

        def find(before):
            return base.find_base(before, self.root, "main")

        self.assertEqual(find(first), first, "on main, the commit before the push")
        for before in ("0" * 40, "f" * 40, "", third):
            self.assertEqual(find(before), second, "unknown: the commit before")
        self.git("checkout", "-q", "-b", "work")
        red = self.commit("the first push")
        self.commit("the second push")
        self.assertEqual(find(red), third, "a second push does not hide the first")
        with self.assertRaises(SystemExit):
            base.find_base("", self.root, "nowhere")


SUITE_CHECK = ["-m", "evals.suite", "--check", "--base", "abc"]


class EvalCheckTests(GuardTestCase):
    def test_what_is_run(self):
        containers, prove = check_evals.CONTAINERS, check_evals.PROVE
        for evals, agent, lock, expected in (
            ([], [], "there", [SUITE_CHECK]),
            ([], [], "gone", [SUITE_CHECK]),
            (["evals/x"], [], "there", [SUITE_CHECK, containers, prove]),
            ([], ["agent/run.py"], "there", [SUITE_CHECK, containers]),
            (["evals/x"], [], "never", [containers, prove]),
        ):
            with self.subTest(evals=evals, agent=agent, lock=lock):
                said, commands = check_evals.plan(evals, agent, lock, "abc")
                self.assertEqual(commands, expected)
                self.assertEqual("NOT CHECKED" in said[-1], lock == "never")

    def test_a_lock_may_be_missing_only_as_long_as_there_never_was_one(self):
        self.git("init", "-q")
        self.commit("start")
        self.assertEqual(check_evals.find_lock(self.root), "never")
        self.write(check_evals.LOCK, "{}")
        self.assertEqual(check_evals.find_lock(self.root), "there")
        self.commit("lock")
        (self.root / check_evals.LOCK).unlink()
        self.assertEqual(check_evals.find_lock(self.root), "gone")
        self.commit("remove it")
        self.commit("later")
        self.assertEqual(check_evals.find_lock(self.root), "gone")

    def test_one_failure_does_not_hide_the_next(self):
        ran = []
        failed = check_evals.run_all([["a"], ["b", "c"]], lambda c: ran.append(c) or 1)
        self.assertEqual((ran, failed), ([["a"], ["b", "c"]], ["a", "b c"]))


PINNED = re.compile(r"uses: +[\w-]+/[\w./-]+@[0-9a-f]{40} # v\d")


RUNS_ANYWAY = "${{ !cancelled() }}"


def find_workflow_faults(text: str) -> list[str]:
    """What would let a job reach a secret or a model, change something, or never end."""
    faults = []
    workflow = yaml.safe_load(text)
    for line in text.splitlines():
        code = line.partition(" #")[0]
        if "uses:" in code and not PINNED.search(line):
            faults.append(f"not pinned to a commit with its version: {line.strip()}")
        if re.search(r"\{\{[^}]*\bsecrets\b|secrets: *inherit|github\.token|GITHUB_TOKEN|API_KEY", code):
            faults.append(f"a secret: {line.strip()}")
        if re.search(r"continue-on-error|\|\| *(true|:|exit 0)(\s|$)", code):
            faults.append(f"a failure that does not count: {line.strip()}")
    # YAML reads the word "on" as true.
    if {"pull_request_target", "workflow_run"} & set(workflow.get("on", workflow.get(True))):
        faults.append("a trigger that gives code of strangers more rights")
    if workflow.get("permissions") != {"contents": "read"}:
        faults.append("permissions are not only: contents: read")
    if "concurrency" not in workflow:
        faults.append("no concurrency group")
    for name, job in workflow["jobs"].items():
        if "permissions" in job:
            faults.append(f"{name}: permissions of its own")
        if "timeout-minutes" not in job:
            faults.append(f"{name}: no timeout")
        if "if" in job and name != "all-checks":
            faults.append(f"{name}: may be skipped")
        for step in job.get("steps", []):
            if step.get("if", RUNS_ANYWAY) != RUNS_ANYWAY:
                faults.append(f"{name}: a step may be skipped")
            keeps = step.get("with", {}).get("persist-credentials", True)
            if "actions/checkout" in step.get("uses", "") and keeps:
                faults.append(f"{name}: checkout leaves its token in the folder")
    return faults


GOOD_WORKFLOW = f"""
on: [push]
permissions:
  contents: read
concurrency: x
jobs:
  a:
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@{'a' * 40} # v7.0.1
        with:
          persist-credentials: false
      - run: python -m unittest
"""


class WorkflowTests(unittest.TestCase):
    def test_the_workflows_of_this_project(self):
        files = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
        self.assertGreaterEqual(len(files), 2)
        for file in files:
            with self.subTest(file.name):
                self.assertEqual(find_workflow_faults(file.read_text("utf-8")), [])

    def test_each_fault_is_found(self):
        self.assertEqual(find_workflow_faults(GOOD_WORKFLOW), [])
        for old, new in (
            ("a" * 40 + " # v7.0.1", "v7"),
            (" # v7.0.1", ""),
            ("python -m unittest", "echo ${{ secrets.NVIDIA }}"),
            ("python -m unittest", "echo ${{ toJSON(secrets) }}"),
            ("python -m unittest", "echo ${{ github.token }}"),
            ("contents: read", "contents: write"),
            ("concurrency: x\n", ""),
            ("    timeout-minutes: 5\n", ""),
            ("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    permissions: write-all\n"),
            ("persist-credentials: false", "fetch-depth: 1"),
            ("[push]", "[pull_request_target]"),
            ("python -m unittest", "python -m unittest || true"),
            ("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    continue-on-error: true\n"),
            ("    timeout-minutes: 5\n", "    timeout-minutes: 5\n    if: github.actor == 'x'\n"),
            ("      - run: python", "      - if: false\n        run: python"),
        ):
            with self.subTest(new):
                self.assertIn(old, GOOD_WORKFLOW)
                self.assertEqual(len(find_workflow_faults(GOOD_WORKFLOW.replace(old, new))), 1)

    def test_the_last_job_waits_for_all_others(self):
        text = (ROOT / ".github" / "workflows" / "tests.yml").read_text("utf-8")
        jobs = yaml.safe_load(text)["jobs"]
        self.assertEqual(set(jobs["all-checks"]["needs"]), set(jobs) - {"all-checks"})


class LockTests(unittest.TestCase):
    def read_names(self, file: str) -> set[str]:
        lines = (ROOT / file).read_text("utf-8").splitlines()
        found = (re.match(r"[A-Za-z0-9_.-]+", line) for line in lines)
        return {match[0].lower().replace("_", "-") for match in found if match}

    def test_everything_that_is_needed_is_locked(self):
        for file in ("requirements.txt", "ci/requirements.txt"):
            with self.subTest(file):
                lock = file.replace(".txt", ".lock")
                self.assertLessEqual(self.read_names(file), self.read_names(lock))

    def test_every_locked_package_has_one_version_and_hashes(self):
        for file in ("requirements.lock", "ci/requirements.lock"):
            text = (ROOT / file).read_text("utf-8")
            for package in re.split(r"\n(?=\S)", re.sub(r"(?m)^#.*\n", "", text)):
                with self.subTest(package.partition("\n")[0]):
                    self.assertRegex(package, r"^[A-Za-z0-9_.-]+==\S+")
                    self.assertIn("--hash=sha256:", package)

    def test_both_locks_agree(self):
        pins = [
            Counter(re.findall(r"(?m)^\S+==\S+", (ROOT / file).read_text("utf-8")))
            for file in ("requirements.lock", "ci/requirements.lock")
        ]
        versions = [{p.partition("==")[0]: p for p in pin} for pin in pins]
        for name in versions[0].keys() & versions[1].keys():
            self.assertLessEqual(
                {p for p in pins[1] if p.startswith(f"{name}==")},
                {p for p in pins[0] if p.startswith(f"{name}==")},
            )
