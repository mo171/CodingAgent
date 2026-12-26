import unittest

from config.config import Config
from context.manager import ContextManager

LONG = "word " * 30_000  # about 30,000 tokens


class Check(unittest.TestCase):
    def setUp(self):
        self.context = ContextManager(Config(), None, None)
        self.context.add_user_message("Look at everything")
        self.number = 0

    def use_tools(self, count):
        """The model asks for `count` results and gets them. Returns their ids."""
        ids = []
        for _ in range(count):
            self.number += 1
            ids.append(f"call_{self.number}")
        function = {"name": "read_file", "arguments": "{}"}
        self.context.get_messages()  # it is asked, so it sees all results until now
        self.context.add_assistant_message(
            None, [{"id": id, "type": "function", "function": function} for id in ids]
        )
        for id in ids:
            self.context.add_tool_result(id, f"{id} {LONG}")
        return ids

    def get_complete(self):
        self.context.prune_tool_outputs()
        return [
            message["tool_call_id"]
            for message in self.context.get_messages()
            if message["role"] == "tool" and LONG in message["content"]
        ]

    def test_old_results_go_during_one_request(self):
        for _ in range(5):
            self.use_tools(1)
        complete = self.get_complete()
        self.assertNotIn("call_1", complete)
        self.assertNotIn("call_2", complete)
        self.assertIn("call_5", complete)

    def test_what_the_model_has_not_read_stays(self):
        self.assertEqual(set(self.use_tools(4)) - set(self.get_complete()), set())

    def test_also_after_older_results(self):
        for _ in range(3):
            self.use_tools(1)
        new = self.use_tools(4)
        complete = self.get_complete()
        self.assertEqual(set(new) - set(complete), set())
        self.assertNotIn("call_1", complete)

    def test_also_with_a_second_request(self):
        self.use_tools(1)
        self.context.add_assistant_message("Done")
        self.context.add_user_message("And now the rest")
        self.assertEqual(set(self.use_tools(4)) - set(self.get_complete()), set())


unittest.main()
