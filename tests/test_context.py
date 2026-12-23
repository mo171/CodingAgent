import json
from pathlib import Path
import re

from client.response import TokenUsage
from context import results
from context.conversation import CLEARED, MAX_RESULT_CHARS, Conversation, Kind
from context.results import ResultStore
from context.summary import build_summary_request, write_summary
from tests.helpers import (
    AgentTestCase,
    full_response,
    text,
    tool_call,
    usage,
)


def call(number, name="read_file", **arguments):
    function = {"name": name, "arguments": json.dumps(arguments)}
    return {"id": f"call_{number}", "type": "function", "function": function}


class ConversationTestCase(AgentTestCase):
    def make(self, window=100_000, **settings) -> Conversation:
        config = self.config(model={"context_window": window}, **settings)
        store = ResultStore(config, "12345678-session")
        return Conversation(config, "SYSTEM", store)

    def step(self, talk, number, content, name="read_file", success=True, **arguments):
        """One reply that calls a tool, and the result."""
        talk.add_assistant("", [call(number, name, **arguments)])
        talk.add_result(f"call_{number}", content, success)

    def shown(self, talk) -> list[str]:
        return [m["content"] for m in talk.messages() if m["role"] == "tool"]


class ViewTests(ConversationTestCase):
    def test_looking_changes_nothing(self):
        talk = self.make()
        talk.add_user("question")
        self.step(talk, 1, "result")
        before = talk.log
        self.assertEqual(talk.messages(), talk.messages())
        talk.size(), talk.fits(100), talk.find_cut(100), talk.find_broken_rules()
        self.assertEqual(talk.log, before)

    def test_missing_results_are_filled_in_even_when_ids_repeat(self):
        talk = self.make()
        for _ in range(2):
            talk.add_user("go")
            talk.add_assistant("", [call(1), call(2)])
            talk.add_result("call_2", "second")
        # The first call was interrupted. The order is that of the calls.
        self.assertEqual(
            self.shown(talk),
            ["Tool call was interrupted before it finished.", "second"] * 2,
        )
        self.assertEqual(talk.find_broken_rules(), [])

    def test_messages_of_the_user_in_a_row_become_one(self):
        talk = self.make()
        talk.add_user("one")
        talk.add_note("two")
        talk.add_user("three")
        roles = [message["role"] for message in talk.messages()]
        self.assertEqual(roles, ["system", "user"])
        self.assertEqual(talk.messages()[1]["content"], "one\n\ntwo\n\nthree")

    def test_the_log_can_be_saved_and_loaded(self):
        talk = self.make(window=20_000)
        talk.add_user("question")
        self.step(talk, 1, "x" * 60_000 + "END")
        talk.shorten_results(0)
        talk.add_summary("story", 1)

        other = self.make(window=20_000)
        other.load(json.loads(json.dumps(talk.to_list())))
        self.assertEqual(other.log, talk.log)
        clean = lambda t: re.sub(r"in .*txt]", "", json.dumps(t.messages()))
        self.assertEqual(clean(other), clean(talk))


class LimitTests(ConversationTestCase):
    def test_room_for_the_reply_is_left(self):
        self.assertEqual(self.make(window=10_000).limit(), 8_500)
        self.assertEqual(self.make(window=256_000).limit(), 240_000)

    def test_learns_when_the_provider_counts_more(self):
        talk = self.make()
        talk.add_user("word " * 1_000)
        talk.sending(0)
        for factor, expected in ((2, 0.5), (0.5, 1), (100, 0.25)):
            with self.subTest(factor):
                talk.received(TokenUsage(prompt_tokens=int(talk.size() * factor)))
                self.assertAlmostEqual(talk.limit() / 85_000, expected, places=2)

    def test_a_refused_request_lowers_the_limit_until_the_model_changes(self):
        talk = self.make()
        talk.add_user("word " * 10_000)
        talk.sending(0)
        talk.refused()
        self.assertFalse(talk.fits(0))
        self.assertLess(talk.limit(), talk.size())

        talk.config.model_name = "other/model"
        self.assertTrue(talk.fits(0))

    def test_everything_is_counted(self):
        talk = self.make()
        empty = talk.size()
        talk.add_assistant("", [call(1, "write_file", content="word " * 5_000)])
        self.assertGreater(talk.size() - empty, 5_000)


class RoomTests(ConversationTestCase):
    def test_old_results_are_cleared_in_one_go(self):
        talk = self.make(window=200_000)
        talk.add_user("the only message")
        for number in range(8):
            self.step(talk, number, "word " * 9_000)
        talk.add_assistant("I have read them", [])

        self.assertGreater(talk.clear_old_results(0), 20_000)
        shown = [content == CLEARED for content in self.shown(talk)]
        self.assertEqual(shown, [True] * 4 + [False] * 4)
        self.assertEqual(talk.clear_old_results(0), 0)

    def test_unread_results_are_never_cleared(self):
        talk = self.make(window=200_000)
        talk.add_user("go")
        self.step(talk, 1, "word " * 9_000)
        self.step(talk, 2, "word " * 9_000)
        self.step(talk, 3, "word " * 9_000)
        talk.add_assistant("", [call(n) for n in range(4, 12)])
        for number in range(4, 12):
            talk.add_result(f"call_{number}", "word " * 9_000)

        self.assertGreater(talk.clear_old_results(0), 0)
        shown = [content == CLEARED for content in self.shown(talk)]
        self.assertEqual(shown, [True] * 3 + [False] * 8)

    def test_a_reply_that_broke_off_has_read_nothing(self):
        talk = self.make(window=20_000)
        talk.add_user("go")
        for number in range(6):
            self.step(talk, number, f"<{number}>" + "word " * 2_500)
        talk.add_assistant("Let me", [], finished=False)
        talk.add_user("again")
        talk.clear_old_results(0)
        self.assertIn("<5>", self.shown(talk)[-1])

    def test_long_results_keep_both_ends_and_a_file_has_all(self):
        talk = self.make(window=20_000)
        talk.add_user("go")
        talk.add_assistant("", [call(n) for n in range(3)])
        contents = [f"<first {n}>\n" + "words\n" * 9_000 + f"<last {n}>" for n in range(3)]
        for number, content in enumerate(contents):
            talk.add_result(f"call_{number}", content)
        self.assertFalse(talk.fits(1_000))

        talk.shorten_results(1_000)
        self.assertTrue(talk.fits(1_000))
        for number, result in enumerate(self.shown(talk)):
            self.assertIn(f"<first {number}>", result)
            self.assertIn(f"<last {number}>", result)
            file = Path(re.search(r"is in (.*)]", result)[1])
            self.assertEqual(file.read_text("utf-8"), contents[number])

    def test_files_of_a_cleared_conversation_are_not_mixed_up(self):
        talk = self.make()
        for content in ("a", "b"):
            talk.clear()
            talk.add_user("go")
            self.step(talk, 1, content * (MAX_RESULT_CHARS + 1))
            file = Path(re.search(r"is in (.*)]", self.shown(talk)[0])[1])
            self.assertEqual(file.read_text("utf-8")[0], content)

    def test_old_files_are_removed(self):
        folder = self.data / "results"
        for number in range(results.KEPT_FOLDERS + 3):
            (folder / f"20200101_{number:06}_old").mkdir(parents=True)
        talk = self.make()
        self.step(talk, 1, "x" * (MAX_RESULT_CHARS + 1))
        names = sorted(file.name for file in folder.iterdir())
        self.assertEqual(len(names), results.KEPT_FOLDERS)
        self.assertTrue(names[-1].endswith("12345678"))

    def test_a_result_that_cannot_be_kept_is_still_shown(self):
        (self.data / "results").write_text("in the way")
        talk = self.make()
        with self.assertLogs("context.results", "WARNING"):
            self.step(talk, 1, "x" * (MAX_RESULT_CHARS + 1) + "END")
        self.assertIn("END", self.shown(talk)[0])


class CutTests(ConversationTestCase):
    def long_talk(self):
        talk = self.make(window=30_000)
        talk.add_user("THE-REQUEST")
        for number in range(12):
            self.step(talk, number, f"<{number}> " + "word " * 1_500)
        return talk

    def test_the_cut_is_never_between_a_call_and_its_result(self):
        talk = self.long_talk()
        cut = talk.find_cut(0)
        self.assertIs(talk.log[cut].kind, Kind.ASSISTANT)

        talk.add_summary("STORY", cut)
        self.assertEqual(talk.find_broken_rules(), [])
        self.assertTrue(talk.fits(0))
        sent = talk.messages()
        self.assertEqual([m["role"] for m in sent[:3]], ["system", "user", "assistant"])
        self.assertIn("STORY", sent[1]["content"])
        self.assertIn("THE-REQUEST", sent[1]["content"])
        self.assertIn("<11>", self.shown(talk)[-1])

    def test_the_cut_is_never_past_results_that_nobody_read(self):
        talk = self.long_talk()
        unread = len(talk.log)
        self.step(talk, 50, "UNREAD " * 5_000)
        talk.add_assistant("Let me", [], finished=False)
        talk.add_user("go on")

        self.assertEqual(talk.find_cut(0), unread)
        talk.add_summary("STORY", unread)
        self.assertEqual(talk.find_broken_rules(), [])

        # The rules notice it if a summary goes too far.
        talk.add_summary("STORY", unread + 2)
        self.assertIn("never saw", talk.find_broken_rules()[0])

    def test_a_little_is_not_worth_a_summary(self):
        talk = self.make(window=2_000)
        talk.add_user("word " * 5_000)
        self.step(talk, 1, "short")
        self.step(talk, 2, "short")
        self.assertFalse(talk.fits(0))
        self.assertIsNone(talk.find_cut(0))

    def test_a_second_summary_builds_on_the_first(self):
        talk = self.long_talk()
        talk.add_summary("FIRST", talk.find_cut(0))
        start = talk.summarised
        for number in range(20, 32):
            self.step(talk, number, f"<{number}> " + "word " * 1_500)
        cut = talk.find_cut(0)
        self.assertGreater(cut, start)

        request = build_summary_request(talk.log, start, cut, 100_000)[1]["content"]
        self.assertIn("FIRST", request)
        self.assertNotIn("<0>", request)
        self.assertIn("<20>", request)

        talk.add_summary("SECOND", cut)
        self.assertNotIn("FIRST", json.dumps(talk.messages()))
        self.assertIn("THE-REQUEST", json.dumps(talk.messages()))


class SummaryTests(ConversationTestCase):
    def test_what_the_harness_knows_is_added(self):
        talk = self.make()
        talk.add_user("first request")
        self.step(talk, 1, "x", path="read.py")
        self.step(talk, 2, "x", path="changed.py")
        self.step(talk, 3, "x", name="edit", path="changed.py")
        self.step(talk, 4, "x", name="edit", path="refused.py", success=False)
        self.step(talk, 5, "x", name="shell", command="pytest", success=False)
        talk.add_user("current request")
        log = talk.log

        result = write_summary("STORY", log, len(log), ["write docs"], 9_000)
        facts = result.partition("STORY")[2]
        self.assertIn("Earlier requests of the user:\n- first request\n", facts)
        self.assertNotIn("current request", facts)
        self.assertIn("Files changed:\n- changed.py\n\nFiles read:\n- read.py\n", facts)
        self.assertNotIn("refused.py", facts)
        self.assertIn("Last command:\n- pytest (failed)", facts)
        self.assertIn("Open to-dos:\n- write docs", facts)

        without = write_summary(None, log, len(log), [], 9_000)
        self.assertIn('- shell({"command": "pytest"}): failed', without)

    async def talk_until_full(self, summary, prompts=("old question", "new question")):
        replies = [
            [text("First"), tool_call("todos", {"items": [{"content": "TO-DO"}]})],
            [text("Not all is done")],
            [text("word " * 9_000), usage()],
            summary,
            [text("Second"), usage()],
        ]
        config = self.config(model={"context_window": 16_000})
        return await self.run_agent(replies, *prompts, config=config)

    async def test_a_summary_replaces_the_start(self):
        _, model, _ = await self.talk_until_full(full_response("SUMMARY"))

        self.assertNotIn("tools", model.requests[3])
        sent = model.requests[4]["messages"]
        self.assertEqual([m["role"] for m in sent], ["system", "user"])
        self.assertIn("SUMMARY", sent[1]["content"])
        self.assertIn("- old question", sent[1]["content"])
        self.assertIn("- TO-DO", sent[1]["content"])
        self.assertTrue(sent[1]["content"].endswith("\n\nnew question"))
        self.assertNotIn("word word", sent[1]["content"])

    async def test_without_a_summary_the_last_steps_take_its_place(self):
        _, model, _ = await self.talk_until_full(full_response(""))
        sent = model.requests[4]["messages"]
        self.assertIn("No summary could be written", sent[1]["content"])
        self.assertIn("todos(", sent[1]["content"])
