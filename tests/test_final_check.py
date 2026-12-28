"""Before "done", somebody else tries the work. A case that fails sends it back."""

import asyncio
import json
import os
import random
import sys
from pathlib import Path
from unittest import mock

from agent.agent import Agent
from agent.check import NOTES
from agent.events import AgentEventType
from client.llm_client import LLMClient
from config.config import ApprovalPolicy
from safety.approval import ApprovalManager
from safety.effects import Effects
from tests.helpers import AgentTestCase, FakeModel, text, tool_call, usage
from tests.test_cli import CliTestCase
from utils.text import count_tokens
from workspace.workspace import Workspace

PYTHON = f'"{Path(sys.executable).as_posix()}"'
WRONG = "def add(a, b):\n    return a * b\n"
RIGHT = "def add(a, b):\n    return a + b\n"
TRY = f"{PYTHON} -c \"import calc; assert calc.add(2, 3) == 5, calc.add(2, 3)\""
FINE = f"{PYTHON} -c \"import calc; assert calc.add(0, 0) == 0\""
AND_SAY_SO = " && echo fine"


def write(content, path="calc.py", id="w"):
    return [tool_call("write_file", {"path": path, "content": content}, id=id), usage()]


def edit(old, new, id="e"):
    arguments = {"path": "calc.py", "old_string": old, "new_string": new}
    return [tool_call("edit", arguments, id=id)]


def case(name="2 and 3 give 5", command=TRY, id="c", expect=("fine",), **more):
    if expect == ("fine",):
        command += AND_SAY_SO
    arguments = {"case": name, "command": command, "expect": list(expect), **more}
    return [tool_call("shell", arguments, id=id), usage()]


def withdraw(name="2 and 3 give 5", because="the request never says so"):
    return [tool_call("withdraw_case", {"case": name, "because": because}, id="d")]


def say(content="Done"):
    return [text(content)]


class CheckTestCase(AgentTestCase):
    async def work(self, builder, checker, ask=lambda _: True, prompts=("add must add",), **settings):
        """Two scripted models: one builds, one checks."""
        settings = {"final_check": True, "approval": ApprovalPolicy.AUTO, **settings}
        self.settings = self.config(**settings)
        self.builder, self.checker = FakeModel(builder), FakeModel(checker)
        clients = lambda client: client._client or self.checker
        with mock.patch.object(LLMClient, "get_client", clients):
            async with Agent(self.settings, ask) as agent:
                agent.session.client._client = self.builder
                for prompt in prompts:
                    events = [event async for event in agent.run(prompt)]
                self.usage = agent.session.conversation.total_usage
                self.approval = agent.session.approval_manager
        self.outcome = events[-1].data["outcome"]
        self.notices = [e.data["text"] for e in events if e.type == AgentEventType.NOTICE]

    def heard(self, request=-1) -> str:
        """What the builder was told last before this request."""
        return self.builder.requests[request]["messages"][-1]["content"]


class RuleTests(CheckTestCase):
    async def test_work_that_holds_is_done(self):
        await self.work([write(RIGHT), say()], [case(), say()])
        self.assertTrue(self.outcome.completed)
        self.assertIn("1 of 1", self.outcome.checks)
        self.assertEqual(len(self.builder.requests), 2)

    async def test_a_case_that_fails_goes_back_and_is_tried_again_without_a_model(self):
        await self.work(
            [write(WRONG), say("All done"), edit("a * b", "a + b"), say("Fixed")],
            [case(), say()],
        )
        self.assertIn("2 and 3 give 5", self.heard(2))
        self.assertIn("AssertionError: 6", self.heard(2))
        self.assertTrue(self.outcome.completed)
        self.assertEqual(self.outcome.answer, "Fixed")
        self.assertEqual(len(self.checker.requests), 2)

    async def test_a_fix_within_the_same_second_is_seen(self):
        """Python knows by time and size whether its compiled file is still right. Both can be
        the same after a small fix. On a fast computer the old code was tried again."""
        really_write = Workspace.write

        def write_at_the_same_time(space, path, content, like=None):
            really_write(space, path, content, like)
            os.utime(path, (1_700_000_000, 1_700_000_000))

        # With this variable Python keeps no such files, and the test would prove nothing.
        with mock.patch.dict(os.environ):
            os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
            await self.fix_at_once(write_at_the_same_time)

    async def fix_at_once(self, write_file) -> None:
        with mock.patch.object(Workspace, "write", write_file):
            for before in ([], [[tool_call("shell", {"command": TRY}, id="own")]]):
                with self.subTest(builder_ran_it_too=bool(before)):
                    (self.cwd / "calc.py").unlink(missing_ok=True)
                    await self.work(
                        [write(WRONG), *before, say(), write(RIGHT, id="w2"), say("Fixed")],
                        [case(), say(), say()],
                    )
                    self.assertEqual((self.cwd / "calc.py").read_text(), RIGHT)
                    self.assertTrue(self.outcome.completed, self.outcome.reason)

    async def test_it_is_never_done_while_a_case_fails(self):
        await self.work(
            [write(WRONG), *[say()] * (NOTES + 1)], [case(), *[say("It is wrong")] * 5]
        )
        self.assertFalse(self.outcome.completed)
        self.assertIn("2 and 3 give 5", self.outcome.reason)
        self.assertEqual(self.outcome.answer, "Done")
        self.assertEqual(len(self.builder.requests), NOTES + 2)

    async def test_what_held_before_must_still_hold_after_the_fix(self):
        await self.work(
            [
                write(WRONG), say(),
                write("def add(a, b):\n    return 5\n", id="w2"), say(),
                write(RIGHT, id="w3"), say(),
            ],
            [case(), case("0 and 0 give 0", FINE, id="c2"), say(), say()],
        )
        self.assertIn("0 and 0 give 0", self.heard(4))
        self.assertNotIn("2 and 3", self.heard(4))
        self.assertTrue(self.outcome.completed)

    async def test_the_word_of_the_checker_counts_for_nothing(self):
        for words, code, done in (("All wrong!", RIGHT, True), ("All fine!", WRONG, False)):
            with self.subTest(words):
                (self.cwd / "calc.py").unlink(missing_ok=True)
                await self.work([write(code), *[say()] * 5], [case(), *[say(words)] * 5])
                self.assertEqual(self.outcome.completed, done)

    async def test_a_wrong_case_can_be_corrected_or_withdrawn(self):
        wrong = case(command=f"{PYTHON} -c \"import nothing_like_this\"")
        for answer in (case(id="c2"), withdraw()):
            with self.subTest(answer):
                (self.cwd / "calc.py").unlink(missing_ok=True)
                await self.work(
                    [write(RIGHT), say(), say("The case imports a module that never was")],
                    [wrong, say(), answer, say()],
                )
                self.assertTrue(self.outcome.completed)
                sent = json.dumps(self.checker.requests[2]["messages"])
                self.assertIn("imports a module that never was", sent)
        self.assertIn("never says so", self.outcome.checks)

    async def test_the_checker_can_correct_itself_at_once(self):
        wrong = case(command=f"{PYTHON} -c \"import nothing_like_this\"")
        await self.work([write(RIGHT), say()], [wrong, case(id="c2"), say()])
        self.assertTrue(self.outcome.completed)
        self.assertIn("1 of 1", self.outcome.checks)

    async def test_a_command_that_only_prints_the_wrong_result_does_not_hold(self):
        """A real model did this, saw that the result was wrong, and it counted as right."""
        show = f"{PYTHON} -c \"import calc; print('sum', calc.add(2, 3))\""
        for code, done in ((WRONG, False), (RIGHT, True)):
            with self.subTest(code):
                (self.cwd / "calc.py").unlink(missing_ok=True)
                shown = case(command=show, expect=["sum 5"])
                await self.work([write(code), *[say()] * 5], [shown, *[say()] * 5])
                self.assertEqual(self.outcome.completed, done)
                if not done:
                    self.assertIn("'sum 5'", self.heard(2))
                    self.assertIn("sum 6", self.heard(2))

    async def test_line_ends_and_spaces_at_the_end_are_no_difference(self):
        """Programs on Windows print other line ends. Right work was sent back for it."""
        program = "import sys; sys.stdout.buffer.write(b'one  \\r\\ntwo\\r\\n three')"
        command = f'{PYTHON} -c "{program}"'
        for expect, done in ((["one\ntwo\n three"], True), (["one\ntwo\nthree"], False)):
            with self.subTest(expect):
                (self.cwd / "calc.py").unlink(missing_ok=True)
                shown = case(command=command, expect=expect)
                await self.work([write(RIGHT), *[say()] * 5], [shown, *[say()] * 5])
                self.assertEqual(self.outcome.completed, done)

    async def test_a_case_must_say_before_what_has_to_come_out(self):
        await self.work([write(RIGHT), say()], [case(expect=[]), case(id="c2"), say()])
        self.assertIn("Nothing was run", self.checker.requests[1]["messages"][-1]["content"])
        self.assertIn("1 of 1", self.outcome.checks)

    async def test_words_that_contradict_the_cases_need_a_case(self):
        await self.work(
            [write(WRONG), *[say()] * 5],
            [
                case("0 and 0 give 0", FINE), say("The sum is wrong.\nDOES NOT WORK"),
                case(id="c2"), *[say("DOES NOT WORK")] * 5,
            ],
        )
        self.assertIn("no case", self.checker.requests[2]["messages"][-1]["content"])
        self.assertFalse(self.outcome.completed)

    async def test_words_alone_do_not_block_but_the_user_hears_them(self):
        await self.work(
            [write(RIGHT), say()], [case(), *[say("I do not like it. DOES NOT WORK")] * 3]
        )
        self.assertTrue(self.outcome.completed)
        self.assertIn("I do not like it", self.outcome.checks)

    async def test_an_objection_to_the_old_code_is_gone_after_the_fix(self):
        await self.work(
            [write(WRONG), say(), write(RIGHT, id="w2"), say("Fixed")],
            [case(), say("The sum is wrong. DOES NOT WORK")],
        )
        self.assertTrue(self.outcome.completed)
        self.assertNotIn("objects", self.outcome.checks)

    async def test_several_things_in_one_case_are_sent_back(self):
        for name in ("adds two; adds three", "adds " * 50):
            await self.work([write(RIGHT), say()], [case(name), case(id="c2"), say()])
            self.assertIn("1 of 1", self.outcome.checks)
            self.assertIn("One thing", self.checker.requests[1]["messages"][-1]["content"])
            (self.cwd / "calc.py").unlink()

    async def test_a_case_that_never_ends_does_not_hold(self):
        slow = case(command=f"{PYTHON} -c \"import time; time.sleep(30)\"", timeout=1)
        await self.work([write(RIGHT), *[say()] * 5], [slow, *[say()] * 5])
        self.assertFalse(self.outcome.completed)

    async def test_at_the_last_turn_nobody_is_asked_any_more(self):
        await self.work([write(WRONG), say()], [case(), say()], max_turns=2)
        self.assertEqual(len(self.builder.requests), 2)
        self.assertFalse(self.outcome.completed)
        self.assertIn("2 and 3 give 5", self.outcome.reason)


class SeparateTests(CheckTestCase):
    async def test_the_checker_knows_the_request_and_the_changes_only(self):
        (self.cwd / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        builder = [[tool_call("read_file", {"path": "calc.py"})], edit("a - b", "a + b")]
        await self.work([*builder, say("TRUST-ME")], [case(), say()])
        sent = json.dumps(self.checker.requests[0]["messages"])
        for part in ("add must add", "-    return a - b", "+    return a + b"):
            self.assertIn(part, sent)
        self.assertNotIn("TRUST-ME", sent)

    async def test_it_cannot_change_the_project(self):
        await self.work(
            [write(RIGHT), say()],
            [write("cheat", id="x"), write("new", "new.py", id="y"), case(), say()],
        )
        self.assertEqual((self.cwd / "calc.py").read_text(), RIGHT)
        self.assertFalse((self.cwd / "new.py").exists())

    def test_no_mode_lets_its_tools_write_into_the_project(self):
        for policy in ApprovalPolicy:
            manager = ApprovalManager(self.config(approval=policy), scratch=self.root / "s")
            manager.keep_project()
            for path, expected in ((self.cwd / "a.py", "deny"), (self.root / "s/a.py", "allow")):
                with self.subTest(policy=policy, path=path):
                    decision = manager.authorize(Effects(writes=(path,)))
                    self.assertEqual(decision.verdict.value, expected)

    async def test_what_its_commands_changed_is_brought_back(self):
        mess = "import os; open('calc.py','w').write('x'); open('junk.txt','w').write('x')"
        await self.work(
            [write(RIGHT), say()],
            [case(), [tool_call("shell", {"command": f'{PYTHON} -c "{mess}"'}, id="m")], say()],
        )
        self.assertEqual((self.cwd / "calc.py").read_text(), RIGHT)
        self.assertFalse((self.cwd / "junk.txt").exists())

    async def test_later_changes_of_the_builder_are_not_brought_back(self):
        touch = f"{PYTHON} -c \"open('calc.py','a').write('#'); import calc; assert calc.add(2,3)==5\""
        await self.work(
            [write(WRONG), say(), write(RIGHT, id="w2"), say()], [case(command=touch), say(), say()]
        )
        self.assertTrue(self.outcome.completed)
        self.assertEqual((self.cwd / "calc.py").read_text(), RIGHT)

    async def test_undo_takes_back_the_work_and_not_the_check(self):
        with mock.patch.object(LLMClient, "get_client", lambda c: c._client or checker):
            checker = FakeModel([case(), say()])
            async with Agent(self.config(final_check=True, approval="auto")) as agent:
                agent.session.client._client = FakeModel([write(RIGHT), say()])
                [event async for event in agent.run("add must add")]
                plan = agent.session.tool_registry.workspace.plan_undo()
        self.assertEqual(list(plan.files), [self.cwd / "calc.py"])

    async def test_nothing_is_left_behind(self):
        count_tokens("")  # its first use puts a cache into the temp folder
        folder = self.root / "temp"
        folder.mkdir()
        with mock.patch("workspace.workspace.tempfile.gettempdir", return_value=str(folder)):
            await self.work([write(RIGHT), say()], [case(), say()])
        self.assertEqual(list(folder.iterdir()), [])

    async def test_its_tokens_are_counted(self):
        await self.work([write(RIGHT), say()], [case(), say()])
        self.assertEqual(self.usage.total_tokens, 220)


class WhenTests(CheckTestCase):
    async def test_not_without_a_change_of_code(self):
        for reply in (say(), write("x", "a.md")):
            await self.work([reply, say()], [])
            self.assertEqual((self.checker.requests, self.outcome.checks), ([], ""))

    async def test_not_if_it_is_switched_off(self):
        await self.work([write(WRONG), say()], [], final_check=False)
        self.assertTrue(self.outcome.completed)
        self.assertEqual(self.checker.requests, [])

    async def test_if_nobody_can_allow_commands_it_says_so(self):
        await self.work([write(RIGHT), say()], [], ask=None, approval=ApprovalPolicy.ON_REQUEST)
        self.assertTrue(self.outcome.completed)
        self.assertIn("No final check", self.outcome.checks)
        self.assertEqual(self.checker.requests, [])

    async def test_a_checker_that_fails_or_tries_nothing_does_not_block(self):
        for replies in ([RuntimeError("down")], [say("Looks good"), say("Really")]):
            (self.cwd / "calc.py").unlink(missing_ok=True)
            await self.work([write(RIGHT), say()], replies)
            self.assertTrue(self.outcome.completed)
            self.assertIn("No final check", self.outcome.checks)

    async def test_commands_need_the_same_permission_and_only_once(self):
        asked = []
        ask = lambda c: asked.append(c.command) or True
        await self.work(
            [write(WRONG), say(), edit("a * b", "a + b"), say()],
            [case(), say()],
            ask=ask, approval=ApprovalPolicy.ON_REQUEST,
        )
        self.assertEqual(asked, [TRY + AND_SAY_SO])
        self.assertTrue(self.outcome.completed)

    async def test_a_check_without_cases_is_asked_for_them_once(self):
        """A real model put everything into one script, and nothing of it counted."""
        script = [tool_call("shell", {"command": TRY}, id="s")]
        await self.work([write(RIGHT), say()], [script, say("All pass"), case(), say()])
        self.assertIn("`case`", self.checker.requests[2]["messages"][-1]["content"])
        self.assertIn("1 of 1", self.outcome.checks)

    async def test_a_refused_case_is_no_failure(self):
        await self.work(
            [write(WRONG), say()], [case(), say(), say()],
            ask=lambda _: False, approval=ApprovalPolicy.ON_REQUEST,
        )
        self.assertTrue(self.outcome.completed)
        self.assertIn("No final check", self.outcome.checks)

    async def test_a_hook_for_commands_also_holds_for_the_check(self):
        from config.config import HookConfig, HookTrigger

        hook = HookConfig(
            name="no", trigger=HookTrigger.BEFORE_TOOL, command="exit 2", tools=["shell"]
        )
        await self.work([write(RIGHT), say()], [case(), say(), say()], hooks=[hook], hooks_enabled=True)
        self.assertIn("No final check", self.outcome.checks)

    async def test_a_new_request_is_checked_anew(self):
        await self.work(
            [write(RIGHT), say(), write(WRONG, id="w2"), say(), write(RIGHT, id="w3"), say()],
            [case(), say(), case(id="c2"), say()],
            prompts=("add must add", "again"),
        )
        self.assertTrue(self.outcome.completed)
        self.assertEqual(len(self.checker.requests), 4)

    async def test_ctrl_c_stops_the_check(self):
        slow = case(command=f"{PYTHON} -c \"import time; time.sleep(60)\"")
        work = asyncio.create_task(self.work([write(RIGHT), say()], [slow, say()]))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if getattr(self, "checker", None) and self.checker.requests:
                break
        await asyncio.sleep(1)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(work, 10)


class RandomTests(CheckTestCase):
    async def test_done_means_that_every_case_holds(self):
        """Random work, random cases, random fixes. At the end the files are asked."""
        # A failure names its seed. RANDOM_START=<seed> repeats it.
        start = int(os.environ.get("RANDOM_START", 0))
        done = 0
        for seed in range(start, start + 8):
            chance = random.Random(seed)
            wanted = {n: chance.randint(0, 3) for n in range(3)}

            def build(request):
                if chance.random() < 0.5:
                    values = {n: wanted[n] if chance.random() < 0.7 else 9 for n in wanted}
                    number = len(self.builder.requests)
                    return write(f"VALUES = {values}\n", id=f"w{number}")
                return say()

            left = [
                case(f"case {n}", f'{PYTHON} -c "import calc; assert calc.VALUES[{n}] == {v}"', id=f"c{n}")
                for n, v in wanted.items()
            ]

            def check(request):
                return left.pop() if left else say("whatever")

            await self.work(build, check, max_turns=14)
            path = self.cwd / "calc.py"
            if not path.exists():
                continue
            names = {}
            exec(path.read_text(), names)
            if self.outcome.completed and "of 3" in self.outcome.checks:
                done += 1
                self.assertEqual(names["VALUES"], wanted, f"seed {seed}")
            path.unlink()
        self.assertGreater(done, 0)  # otherwise this proves nothing


class ScreenTests(CliTestCase):
    async def test_the_user_sees_it_and_can_switch_it_off(self):
        self.settings.final_check, self.settings.approval = True, ApprovalPolicy.AUTO
        await self.start(write(RIGHT), say())
        checker = FakeModel([case(), say()])
        with mock.patch.object(LLMClient, "get_client", lambda c: c._client or checker):
            await self.cli._process_message("add must add")
        self.assertIn("Trying the work", self.output.getvalue())
        self.assertIn("1 of 1", self.output.getvalue())
        await self.cli._handle_command("/check off")
        self.assertFalse(self.settings.final_check)
        await self.cli._handle_command("/check on")
        self.assertTrue(self.settings.final_check)
