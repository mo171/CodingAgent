import itertools
import unittest
from unittest import mock

import httpx
import openai

from agent.outcome import Status
from agent.progress import Progress
from agent.run import AskAgain, AskShorter, Finish, Limits, RunTools, Turn, next_step
from client.llm_client import LLMClient
from client.response import ToolCall
from client.stop import Stop
from tests.helpers import (
    AgentTestCase,
    FakeModel,
    finish,
    text,
    tool_call,
    tool_fragment,
)
from tools.base import ToolInvocation, ToolResult
from tools.subagents import CODE_REVIEWER, SubagentTool

REQUEST = httpx.Request("POST", "http://model.test")
CALL = ToolCall("1", "list_dir")


class DecisionTests(unittest.TestCase):
    def test_every_way_to_stop_has_a_decision(self):
        for stop, words, calls in itertools.product(Stop, ("", "Hi"), ([], [CALL])):
            with self.subTest(stop, text=words, calls=len(calls)):
                step = next_step(Turn(words, calls, stop, error="why"), Limits())

                if stop is Stop.TOOL_CALLS or (stop is Stop.CUT_OFF and calls):
                    self.assertEqual(step, RunTools())
                elif stop is Stop.DONE:
                    self.assertEqual(step.outcome.status, Status.COMPLETED)
                    self.assertEqual(step.outcome.answer, words)
                elif stop in {Stop.CUT_OFF, Stop.EMPTY}:
                    self.assertIsInstance(step, AskAgain)
                elif stop is Stop.OVERFLOW and not words:
                    self.assertEqual(step, AskShorter())
                elif stop is Stop.RETRYABLE and not words:
                    self.assertIsInstance(step, AskAgain)
                    self.assertGreater(step.wait, 0)
                else:
                    self.assertEqual(step.outcome.status, Status.FAILED)
                    self.assertIsNone(step.outcome.answer)
                    self.assertTrue(step.outcome.reason)

    def test_an_unknown_way_to_stop_is_loud(self):
        with self.assertRaises(ValueError):
            next_step(Turn(stop="new"), Limits())

    def test_every_problem_ends_the_run_if_it_stays(self):
        for stop, allowed in Limits.ALLOWED.items():
            with self.subTest(stop):
                limits = Limits()
                steps = [next_step(Turn(stop=stop), limits) for _ in range(allowed + 1)]
                self.assertFalse([s for s in steps[:-1] if isinstance(s, Finish)])
                self.assertIsInstance(steps[-1], Finish)
                self.assertFalse(steps[-1].outcome.completed)

                limits.refill()
                self.assertNotIsInstance(next_step(Turn(stop=stop), limits), Finish)

    def test_waits_as_long_as_the_provider_asks(self):
        turn = Turn(stop=Stop.RETRYABLE, error="busy", retry_after=7)
        self.assertEqual(next_step(turn, Limits()).wait, 7)

        turn.retry_after = 3_600
        self.assertEqual(next_step(turn, Limits()).outcome.reason, "busy")


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.progress = Progress()

    def turn(self, *calls):
        """Each call is (name, output, success). Returns the warnings and the end."""
        self.progress.start_turn()
        warnings = [
            self.progress.record(
                name,
                {},
                ToolResult(success, output, None if success else "failed"),
            )
            for name, output, success in calls
        ]
        return [bool(warning) for warning in warnings], self.progress.end_turn()

    def test_the_same_result_again_and_again(self):
        call = ("grep", "nothing", True)
        results = [self.turn(call) for _ in range(5)]
        self.assertEqual([w for w, _ in results], [[False], [False], [True], [True], [True]])
        self.assertEqual([bool(end) for _, end in results], [False] * 4 + [True])
        self.assertIn("grep", results[-1][1])

    def test_a_new_result_is_progress(self):
        for number in range(20):
            self.assertEqual(self.turn(("status", f"{number}%", True)), ([False], None))
            self.assertTrue(self.progress.moved)

    def test_going_in_a_circle(self):
        ends = [
            bool(self.turn(("a", "1", True))[1] or self.turn(("b", "2", True))[1])
            for _ in range(5)
        ]
        self.assertEqual(ends, [False] * 4 + [True])

    def test_testing_after_every_edit_is_no_circle(self):
        for number in range(10):
            self.assertIsNone(self.turn(("edit", f"change {number}", True))[1])
            warnings, end = self.turn(("test", "1 failed", False))
            self.assertEqual((warnings, end), ([False], None))

    def test_equal_calls_in_one_reply_count_once(self):
        call = ("grep", "nothing", True)
        self.assertEqual(self.turn(*[call] * 6), ([False] * 6, None))

    def test_many_failed_turns(self):
        ends = [self.turn(("shell", f"error {n}", False))[1] for n in range(6)]
        self.assertEqual([bool(end) for end in ends], [False] * 5 + [True])
        self.assertFalse(self.progress.moved)

    def test_one_success_starts_the_count_again(self):
        for number in range(5):
            self.turn(("shell", f"error {number}", False))
        self.turn(("shell", "error", False), ("read", "content", True))
        self.assertIsNone(self.turn(("shell", "error 9", False))[1])


class RunTests(AgentTestCase):
    def outcome(self, events):
        return events[-1].data["outcome"]

    async def test_parts_of_an_answer_are_joined(self):
        events, model, _ = await self.run_agent(
            [[text("One, tw"), finish("length")], [text("o, three.")]]
        )
        self.assertEqual(events[-1].data["response"], "One, two, three.")
        sent = model.requests[1]["messages"]
        self.assertEqual(sent[-2]["content"], "One, tw")
        self.assertIn("Continue exactly", sent[-1]["content"])

    async def test_words_before_a_tool_are_not_part_of_the_answer(self):
        events, _, _ = await self.run_agent(
            [
                [text("Let me lo"), finish("length")],
                [text("ok."), tool_call("list_dir")],
                [text("Done")],
            ]
        )
        self.assertEqual(events[-1].data["response"], "Done")

    async def test_a_call_that_was_cut_off_does_not_run_but_the_others_do(self):
        _, _, messages = await self.run_agent(
            [
                [
                    tool_call("write_file", {"path": "a.txt", "content": "x"}, id="1"),
                    tool_fragment('{"path": "b.txt", "con', "write_file", "2", index=1),
                    finish("length"),
                ],
                [text("Done")],
            ]
        )
        self.assertTrue((self.cwd / "a.txt").exists())
        self.assertFalse((self.cwd / "b.txt").exists())
        first, second = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertNotIn("cut off", first)
        self.assertIn("cut off", second)

    async def test_a_reply_that_breaks_off_without_a_reason(self):
        def without_reason(content):
            async def chunks():
                yield text(content)

            return chunks()

        # A provider that never gives a reason is taken as it is.
        events, model, _ = await self.run_agent(lambda _: without_reason("Hi"))
        self.assertEqual(events[-1].data["response"], "Hi")
        self.assertEqual(len(model.requests), 1)

        # One that did before has lost the rest.
        replies = [[tool_call("list_dir")], without_reason("Do"), [text("ne")]]
        events, _, _ = await self.run_agent(replies)
        self.assertEqual(events[-1].data["response"], "Done")

    async def test_errors_that_stay_end_the_run_as_failed(self):
        down = openai.APIConnectionError(request=REQUEST)
        events, model, _ = await self.run_agent([down])
        self.assertEqual(len(model.requests), 4)
        self.assertEqual(self.outcome(events).status, Status.FAILED)

    async def test_what_cannot_get_better_is_not_tried_again(self):
        response = httpx.Response(401, request=REQUEST)
        error = openai.AuthenticationError("bad key", response=response, body=None)
        events, model, _ = await self.run_agent([error])
        self.assertEqual(len(model.requests), 1)
        self.assertIn("bad key", self.outcome(events).reason)

    async def test_filtered_and_unknown_replies_do_not_count_as_answers(self):
        for reason in ("content_filter", "something_new"):
            with self.subTest(reason):
                events, _, messages = await self.run_agent(
                    [[text("Hm"), tool_call("list_dir"), finish(reason)]]
                )
                self.assertEqual(self.outcome(events).status, Status.FAILED)
                # A call that will never run must not stay in the history.
                self.assertNotIn("tool_calls", messages[-1])

    async def test_a_mistake_in_the_harness_is_an_outcome_too(self):
        with (
            mock.patch("agent.run.next_step", side_effect=KeyError("oops")),
            self.assertLogs("agent.run", "ERROR"),
        ):
            events, _, _ = await self.run_agent([[text("Hi")]])
        self.assertEqual(self.outcome(events).status, Status.FAILED)
        self.assertIn("oops", self.outcome(events).reason)

    async def test_a_limit_is_stopped_and_not_completed(self):
        events, _, _ = await self.run_agent(
            lambda _: [text("Working"), tool_call("list_dir")],
            config=self.config(max_turns=2),
        )
        self.assertEqual(self.outcome(events).status, Status.STOPPED)
        # Not completed, but it says how far it came.
        self.assertEqual(events[-1].data["response"], "Working")

    async def test_a_failed_subagent_says_so(self):
        response = httpx.Response(401, request=REQUEST)
        error = openai.AuthenticationError("bad key", response=response, body=None)
        model = FakeModel([[text("Looking"), tool_call("list_dir")], error])
        with mock.patch.object(LLMClient, "get_client", return_value=model):
            result = await SubagentTool(self.config(), CODE_REVIEWER).execute(
                ToolInvocation({"goal": "look"}, self.cwd)
            )
        self.assertFalse(result.success)
        self.assertIn("bad key", result.error)
        self.assertIn("Looking", result.output)
