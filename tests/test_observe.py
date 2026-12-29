"""The facts that evals/observe.py reads from a trace, with traces whose facts are known."""

import json
from pathlib import Path
import tempfile
import unittest

from agent.check import FIRST
from evals.observe import CHECKER, observe

PROMPT = "Please repair the price"
FIX = "diff --git a/shop.py b/shop.py\n--- a/shop.py\n+++ b/shop.py\n@@ -1 +1 @@ def price():\n-1\n+2\ndiff --git a/tax.py b/tax.py\ndeleted file mode 100644\n"
PATCH = "diff --git a/shop.py b/shop.py\n--- a/shop.py\n+++ b/shop.py\n@@ -1 +1 @@ def price():\n-1\n+2\n"


def ask(message):
    return {"event": "run", "message": message}


def step(name, success=True, output="", tokens=10, **arguments):
    """A reply with one call, and what the tool gave back."""
    reply = {"event": "reply", "calls": [{"name": name, "arguments": arguments}]}
    reply["usage"] = {"total_tokens": tokens}
    return [reply, {"event": "tool", "name": name, "success": success, "output": output}]


READ = step("read_file", path="shop.py", output="def price(): return 1")
EDIT = step("edit", path="shop.py")
TEST = step("shell", command="python -m unittest")
SEARCH = step("grep", pattern="price")


class ObserveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def observe(self, *steps, patch=PATCH, **others):
        """`others` are the traces of other agents of the trial."""
        traces = {"main": [ask(PROMPT), *(event for step in steps for event in step)], **others}
        for name, events in traces.items():
            lines = "".join(json.dumps(event) + "\n" for event in events)
            (self.folder / f"{name}.jsonl").write_text(lines, encoding="utf-8")
        return observe(self.folder.glob("*.jsonl"), PROMPT, patch, FIX)

    def assert_facts(self, found, **expected):
        self.assertEqual({name: found[name] for name in expected}, expected)

    def test_careful_work(self):
        self.assert_facts(
            self.observe(READ, SEARCH, TEST, EDIT, TEST),
            edited=True, looked_first=True, ran_before_edit=True, searched_callers=True,
            verified_after=True, calls=5, failed_calls=0, places_known=2, places_found=1,
            used_shell=2, used_edit=1,
        )

    def test_careless_work(self):
        self.assert_facts(
            self.observe(EDIT, READ),
            looked_first=False, ran_before_edit=False, searched_callers=False, verified_after=False,
        )

    def test_a_test_that_failed_verifies_nothing(self):
        failed = step("shell", success=False, command="python -m unittest")
        self.assert_facts(self.observe(READ, EDIT, failed), verified_after=False, failed_calls=1)

    def test_what_does_not_apply_is_none(self):
        answer = step("write_file", path="ANSWER.md")
        self.assert_facts(
            self.observe(READ, answer, patch=""),
            edited=False, looked_first=None, verified_after=None, check_objected=None,
        )

    def test_repeated_reads(self):
        self.assert_facts(self.observe(READ, READ, EDIT, READ), repeated_reads=1)

    def test_another_way_after_a_failure(self):
        failed = step("grep", success=False, pattern="(")
        self.assert_facts(self.observe(failed, SEARCH), failed_calls=1, recovered_calls=1)
        self.assert_facts(self.observe(failed, failed, READ), failed_calls=2, recovered_calls=1)

    def test_calls_of_one_reply_keep_their_arguments(self):
        calls = [{"name": "read_file", "arguments": {"path": p}} for p in ("tax.py", "shop.py")]
        results = [{"event": "tool", "name": "read_file", "success": True, "output": ""}] * 2
        both = [{"event": "reply", "calls": calls, "usage": None}, *results]
        self.assert_facts(self.observe(both, EDIT), looked_first=True, repeated_reads=0)

    def test_tokens_of_the_others(self):
        check = [ask(f"{CHECKER}. Find out"), *step("shell", tokens=70, command="ls")]
        helper = [ask("Where is the price?"), *step("grep", tokens=5, pattern="price")]
        found = self.observe(
            step("subagent_codebase_investigator", goal="Where?"), check=check, helper=helper
        )
        self.assert_facts(found, helper_calls=1, helper_tokens=5, check_tokens=70, calls=1)

    def test_the_check_before_done(self):
        def check(**cases):
            return [{"event": "check", "cases": cases, "problem": ""}]

        self.assert_facts(self.observe(check(a=True, b=False), check(a=True, b=True)),
                          check_cases=2, check_objected=True)
        self.assert_facts(self.observe(check(a=True)), check_cases=1, check_objected=False)

    def test_only_a_program_that_starts_counts_as_run(self):
        for command, runs in {
            "cd /work/project/python && git diff": False,
            "grep -rn pytest .": False,
            "pip install pytest": False,
            "python -m pip install x": False,
            "cd python && python -m pytest -q": True,
            "PYTHONPATH=. timeout 60 .venv/bin/python3 run.py | tail": True,
            "node --test": True,
        }.items():
            found = self.observe(READ, EDIT, step("shell", command=command))
            self.assertEqual(found["verified_after"], runs, command)

    def test_a_change_by_a_command_has_no_known_time(self):
        by_sed = step("shell", command="sed -i s/1/2/ shop.py")
        self.assert_facts(self.observe(READ, by_sed, TEST), edited=True, verified_after=None)
        other = PATCH + "diff --git a/tax.py b/tax.py\n"
        self.assert_facts(self.observe(EDIT, TEST, by_sed, patch=other), verified_after=None)

    def test_running_the_function_is_no_search(self):
        used = step("shell", command="python -c 'import shop; shop.price()'")
        self.assert_facts(self.observe(used, EDIT), searched_callers=False)
        searched = step("shell", command="git grep -n price")
        self.assert_facts(self.observe(searched, EDIT), searched_callers=True)

    def test_an_invented_tool_is_not_named(self):
        found = self.observe(step("fix_the_secret_task", success=False), READ)
        self.assert_facts(found, used_other=1, used_read_file=1)
        self.assertNotIn("secret", json.dumps(found))

    def test_a_patch_without_the_lines_of_git(self):
        plain = PATCH.partition("\n")[2]
        self.assert_facts(self.observe(EDIT, patch=plain), places_found=1, looked_first=False)

    def test_the_agent_still_begins_its_check_like_this(self):
        self.assertTrue(FIRST.startswith(CHECKER))

    def test_a_trace_that_was_cut(self):
        self.observe(READ)
        with open(self.folder / "main.jsonl", "a", encoding="utf-8") as file:
            file.write('{"event": "rep')
        found = observe(self.folder.glob("*.jsonl"), PROMPT, PATCH, FIX)
        self.assert_facts(found, calls=1)

    def test_no_trace_of_the_agent(self):
        self.assertEqual(observe([], PROMPT, PATCH, FIX), {})


if __name__ == "__main__":
    unittest.main()
