"""The agent asks a question: who answers, and what becomes of the answer."""

import asyncio
import json
import signal
import threading
import time
from unittest import mock

from agent.agent import Agent
from config.config import ApprovalPolicy
from context.conversation import CLEARED
from context.summary import write_summary
import main
from tests.helpers import AgentTestCase, FakeModel, text, tool_call
from tests.test_cli import CliTestCase
from tests.test_context import ConversationTestCase, call
from tools.base import Question

ASK = {"question": "Which database?", "options": ["Postgres", "SQLite"]}


def ask(id="call_1", index=0, **arguments):
    return tool_call("ask_user", arguments or ASK, id=id, index=index)


def write(name, id="call_2", index=1):
    arguments = {"path": name, "content": "x"}
    return tool_call("write_file", arguments, id=id, index=index)


class AskTestCase(AgentTestCase):
    async def talk(self, *replies, answers=None, approve=True, config=None):
        """Without `answers` nobody can answer."""
        self.asked, self.approvals = [], []
        left = list(answers or [])

        def answer(question: Question) -> str | None:
            self.asked.append(question)
            return left.pop(0)

        def confirm(confirmation) -> bool:
            self.approvals.append(confirmation)
            return approve

        self.model = FakeModel(list(replies))
        callback = None if answers is None else answer
        async with Agent(config or self.config(), confirm, callback) as agent:
            agent.session.client._client = self.model
            events = [event async for event in agent.run("Store the data")]
            messages = agent.session.conversation.messages()
        self.outcome = events[-1].data["outcome"]
        self.results = [m["content"] for m in messages if m["role"] == "tool"]


class AnswerTests(AskTestCase):
    async def test_the_answer_reaches_the_model(self):
        await self.talk([ask()], [text("Done")], answers=["Postgres"])
        self.assertEqual(self.asked, [Question("Which database?", ("Postgres", "SQLite"))])
        self.assertIn("Postgres", self.results[0])
        self.assertTrue(self.outcome.completed)

    async def test_no_answer_leaves_the_decision_to_the_model(self):
        await self.talk([ask()], [text("Done")], answers=[None])
        self.assertIn("no answer", self.results[0])
        self.assertIn("assumed", self.results[0])
        self.assertTrue(self.outcome.completed)

    async def test_in_a_script_it_says_that_nobody_can_answer(self):
        await self.talk([ask()], [text("I assumed SQLite")])
        self.assertIn("Nobody can answer", self.results[0])
        self.assertIn("assumed", self.results[0])
        self.assertTrue(self.outcome.completed)

    async def test_it_never_needs_a_permission(self):
        for policy in ApprovalPolicy:
            with self.subTest(policy):
                config = self.config(approval=policy)
                await self.talk([ask()], [text("Done")], answers=["SQLite"], config=config)
                self.assertEqual((len(self.asked), self.approvals), (1, []))

    async def test_wrong_questions_are_not_shown(self):
        wrong = [{"question": "  "}, {"question": "Q", "options": list("abcde")}]
        wrong += [{"question": "Q", "options": ["a", " "]}]
        for arguments in wrong:
            with self.subTest(arguments):
                await self.talk([ask(**arguments)], [text("Done")], answers=["x"])
                self.assertEqual(self.asked, [])
                self.assertIn("Invalid parameters", self.results[0])

    async def test_a_question_does_not_need_options(self):
        await self.talk([ask(question="Its name?")], [text("Done")], answers=["Ada"])
        self.assertEqual(self.asked, [Question("Its name?")])


class SameReplyTests(AskTestCase):
    """What came in one reply with the question was written without the answer."""

    async def test_a_change_waits_until_the_model_knows_the_answer(self):
        await self.talk([ask(), write("a.txt")], [text("Done")], answers=["SQLite"])
        self.assertFalse((self.cwd / "a.txt").exists())
        self.assertIn("before you knew the answer", self.results[1])

    async def test_a_command_waits_too(self):
        command = tool_call("shell", {"command": "echo 1 > a.txt"}, id="2", index=1)
        await self.talk([ask(), command], [text("Done")], answers=["SQLite"])
        self.assertEqual(self.approvals, [])
        self.assertFalse((self.cwd / "a.txt").exists())

    async def test_without_an_answer_it_goes_on(self):
        for answers in (None, [None]):
            with self.subTest(answers):
                (self.cwd / "a.txt").unlink(missing_ok=True)
                await self.talk([ask(), write("a.txt")], [text("Done")], answers=answers)
                self.assertTrue((self.cwd / "a.txt").exists())

    async def test_what_changes_nothing_goes_on(self):
        more = [
            tool_call("list_dir", id="2", index=1),
            ask(id="3", index=2, question="And the port?"),
            tool_call("todos", {"items": [{"content": "a"}]}, id="4", index=3),
        ]
        await self.talk([ask(), *more], [text("Done")], answers=["SQLite", "80"])
        self.assertEqual(len(self.asked), 2)
        self.assertNotIn("before you knew", "".join(self.results))

    async def test_a_change_before_the_question_is_made(self):
        reply = [write("a.txt", id="1", index=0), ask(id="2", index=1)]
        await self.talk(reply, [text("Done")], answers=["SQLite"])
        self.assertTrue((self.cwd / "a.txt").exists())

    async def test_the_next_reply_may_change_files(self):
        replies = [ask()], [write("a.txt")], [text("Done")]
        await self.talk(*replies, answers=["SQLite"])
        self.assertTrue((self.cwd / "a.txt").exists())


class RefusalTests(AskTestCase):
    async def test_an_answer_can_change_a_refusal_but_is_no_permission(self):
        outside = str(self.root / "a.txt")
        replies = [write(outside)], [ask()], [write(outside)], [text("Done")]
        for answers, times in ((["yes, do it"], 2), ([None], 1)):
            with self.subTest(answers):
                await self.talk(*replies, answers=answers, approve=False)
                self.assertEqual(len(self.approvals), times)
                self.assertFalse((self.root / "a.txt").exists())


class MemoryTests(ConversationTestCase):
    """An answer is something the user said, so it must not get lost."""

    def fill(self, answers=1):
        talk = self.make(window=200_000)
        talk.add_user("the only message")
        for number in range(answers):
            arguments = {"question": f"Question {number}?"}
            talk.add_assistant("", [call(f"q{number}", "ask_user", **arguments)])
            talk.add_result(f"call_q{number}", f"ANSWER {number}", from_user=True)
        for number in range(8):
            self.step(talk, number, "word " * 9_000)
        talk.add_assistant("I have read them", [])
        return talk

    def test_it_is_not_cleared_with_the_old_results(self):
        talk = self.fill()
        self.assertGreater(talk.clear_old_results(0), 20_000)
        self.assertEqual(self.shown(talk)[:2], ["ANSWER 0", CLEARED])
        self.assertEqual(talk.clear_old_results(0), 0)
        self.assertEqual(talk.find_broken_rules(), [])

    def test_it_is_still_there_after_loading(self):
        talk = self.fill()
        talk.clear_old_results(0)
        again = self.make(window=200_000)
        again.load(json.loads(json.dumps(talk.to_list())))
        self.assertEqual(self.shown(again)[0], "ANSWER 0")

    def test_a_summary_names_question_and_answer(self):
        log = self.fill(answers=2).log
        long_request = "with many words " * 1_000
        for story in ("STORY " * 5_000, None):
            result = write_summary(story, log, len(log), [long_request], 3_000)
            for number in range(2):
                self.assertIn(f"- Question {number}? ANSWER {number}", result)
            self.assertLess(len(result), 3_500)

    def test_without_answers_a_summary_is_as_before(self):
        log = self.fill(answers=0).log
        self.assertNotIn("answer", write_summary("STORY", log, len(log), [], 3_000).lower())


class ScreenTests(CliTestCase):
    def reply(self, typed, options=("Postgres", "SQLite")) -> str | None:
        with mock.patch.object(self.cli.tui.console, "input", return_value=typed):
            return self.cli._ask_question(Question("Which [/x] database?", tuple(options)))

    def test_a_letter_picks_an_answer(self):
        for typed in ("b", "B", " b ", "b)", "b."):
            self.assertEqual(self.reply(typed), "SQLite")
        self.assertIn("Which [/x] database?", self.output.getvalue())
        self.assertIn("b) SQLite", self.output.getvalue())

    def test_anything_else_is_an_answer_of_its_own(self):
        self.assertEqual(self.reply("a file"), "a file")
        self.assertEqual(self.reply("c"), "c")
        self.assertEqual(self.reply("a", options=()), "a")
        # A number is never mistaken for a position in the list.
        self.assertEqual(self.reply("2", options=["10", "5"]), "2")

    def test_only_enter_is_no_answer(self):
        self.assertIsNone(self.reply("  "))

    def test_the_end_of_the_input_is_no_answer(self):
        with mock.patch.object(self.cli.tui.console, "input", side_effect=EOFError):
            self.assertIsNone(self.cli._ask_question(Question("Q")))
        self.assertFalse(self.cli._waiting_for_user)

    async def test_it_still_works_after_resume(self):
        agent = await self.start([ask()], [text("Done")])
        await self.cli._handle_command("/save")
        await self.cli._handle_command(f"/resume {agent.session.session_id}")
        agent.session.client._client = self.model
        with mock.patch.object(self.cli.tui.console, "input", return_value="a"):
            await self.cli._process_message("go")
        self.assertIn("Postgres", self.model.requests[1]["messages"][-1]["content"])

    async def test_ctrl_c_at_the_question_stops_the_request(self):
        await self.start([ask(), write("a.txt")], [text("Done")])
        with mock.patch.object(self.cli.tui.console, "input", side_effect=KeyboardInterrupt):
            await self.cli._run_interruptible(self.cli._process_message("go"))
        self.assertEqual(len(self.model.requests), 1)
        self.assertFalse((self.cwd / "a.txt").exists())
        self.assertIn("Interrupted", self.output.getvalue())

    async def test_ctrl_c_stops_a_single_request_too(self):
        def wait(*args, **kwargs):
            threading.Timer(0.2, lambda: signal.raise_signal(signal.SIGINT)).start()
            for _ in range(500):
                time.sleep(0.01)  # a signal inside of an Event can leave its lock held

        model = FakeModel([[ask()], [text("Done")]])
        handler = signal.getsignal(signal.SIGINT)
        with (
            mock.patch.object(self.cli.tui.console, "input", wait),
            mock.patch("client.llm_client.LLMClient.get_client", return_value=model),
            mock.patch.object(main.sys.stdin, "isatty", return_value=True, create=True),
        ):
            result = await asyncio.wait_for(self.cli.run_single("go"), 15)
        self.assertIsNone(result)
        self.assertEqual(len(model.requests), 1)
        self.assertIs(signal.getsignal(signal.SIGINT), handler)

    async def test_a_script_is_not_asked(self):
        model = FakeModel([[ask()], [text("Done")]])
        with (
            mock.patch.object(self.cli.tui.console, "input", side_effect=AssertionError),
            mock.patch("client.llm_client.LLMClient.get_client", return_value=model),
            mock.patch.object(main.sys.stdin, "isatty", return_value=False, create=True),
        ):
            self.assertEqual(await self.cli.run_single("go"), "Done")
        self.assertIn("Which database?", self.output.getvalue())
