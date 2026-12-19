import json

from client.response import TokenUsage
from context.manager import ContextManager
from tests.helpers import AgentTestCase, full_response, text, usage


class ContextTests(AgentTestCase):
    def manager(self, **settings) -> ContextManager:
        return ContextManager(self.config(**settings), None, None)

    def test_threshold_is_eighty_percent(self):
        manager = self.manager()
        manager.set_latest_usage(TokenUsage(total_tokens=204_800))
        self.assertFalse(manager.needs_compression())
        manager.set_latest_usage(TokenUsage(total_tokens=204_801))
        self.assertTrue(manager.needs_compression())

    def test_counts_by_itself_when_usage_is_never_reported(self):
        manager = self.manager(model={"context_window": 20_000})
        self.assertFalse(manager.needs_compression())
        manager.add_user_message("word " * 20_000)
        self.assertTrue(manager.needs_compression())

    def test_clear_also_forgets_the_usage(self):
        manager = self.manager()
        manager.set_latest_usage(TokenUsage(total_tokens=250_000))
        manager.clear()
        self.assertFalse(manager.needs_compression())

    def test_tool_calls_are_counted(self):
        manager = self.manager()
        function = {"name": "write_file", "arguments": "word " * 5000}
        manager.add_assistant_message(None, [{"id": "1", "function": function}])
        self.assertGreater(manager._messages[-1].token_count, 5000)

    def test_old_tool_results_are_pruned_once(self):
        manager = self.manager()
        manager.add_user_message("one")
        manager.add_user_message("two")
        for number in range(8):
            manager.add_tool_result(str(number), "word " * 10_000)
        manager.add_assistant_message("I have read them")

        self.assertEqual(manager.prune_tool_outputs(), 5)
        pruned = [m.pruned_at is not None for m in manager._messages[2:-1]]
        self.assertEqual(pruned, [True] * 5 + [False] * 3)
        self.assertEqual(manager.prune_tool_outputs(), 0)

    def test_one_long_task_is_pruned_too(self):
        manager = self.manager()
        manager.add_user_message("the only message")
        for number in range(8):
            manager.add_tool_result(str(number), "word " * 10_000)
        manager.add_assistant_message("I have read them")

        self.assertEqual(manager.prune_tool_outputs(), 5)

    def test_results_the_model_has_not_seen_are_never_pruned(self):
        manager = self.manager()
        manager.add_user_message("one")
        manager.add_user_message("two")
        manager.add_tool_result("old", "word " * 30_000)
        manager.add_assistant_message("Now I read three more")
        for number in range(3):
            manager.add_tool_result(str(number), "word " * 25_000)

        self.assertEqual(manager.prune_tool_outputs(), 1)
        pruned = [m.tool_call_id for m in manager._messages if m.pruned_at]
        self.assertEqual(pruned, ["old"])

    def test_open_tool_calls_are_closed_even_when_ids_repeat(self):
        manager = self.manager()
        calls = [{"id": "1", "function": {}}, {"id": "2", "function": {}}]

        manager.add_assistant_message(None, calls)
        manager.add_tool_result("1", "answer")
        manager.add_tool_result("2", "answer")
        manager.add_user_message("next")
        manager.add_assistant_message(None, calls)
        manager.add_tool_result("1", "answer")

        self.assertEqual(manager.close_open_tool_calls(), 1)
        self.assertEqual(manager._messages[-1].tool_call_id, "2")
        self.assertEqual(manager.close_open_tool_calls(), 0)

    async def test_summary_keeps_the_new_question(self):
        _, model, _ = await self.run_agent(
            [
                [text("First"), usage(total_tokens=250_000)],
                full_response("SUMMARY"),
                [text("Second"), usage()],
            ],
            "old question",
            "new question",
        )

        sent = model.requests[2]["messages"]
        self.assertEqual(
            [message["role"] for message in sent],
            ["system", "user", "assistant", "user"],
        )
        self.assertIn("SUMMARY", sent[1]["content"])
        self.assertEqual(sent[3]["content"], "new question")
        self.assertNotIn("First", json.dumps(sent[1:]))

    async def test_failed_summary_keeps_the_history(self):
        _, model, _ = await self.run_agent(
            [
                [text("First"), usage(total_tokens=250_000)],
                full_response(""),
                [text("Second")],
            ],
            "old question",
            "new question",
        )
        self.assertEqual(model.requests[2]["messages"][1]["content"], "old question")
