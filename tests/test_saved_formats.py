"""Everything the agent keeps on the disk: it comes back as it was, and what is damaged is
named and never taken for good.

What goes wrong today is in tests/test_faults.py: sessions with one odd entry, memory that is
set aside without a word, a list of trusted folders with another shape, a damaged archive.
"""

from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import random
import sqlite3
import unittest
from unittest import mock

from agent.persistence import PersistenceManager, SessionSnapshot
from agent.plan import Plan
from agent.trace import Trace
from client.response import TokenUsage
from codeindex.indexer import CodeIndex
from codeindex.store import SCHEMA_VERSION
from context.conversation import CLEARED, INTERRUPTED, Conversation
from context.results import ResultStore
from safety import trust
from tests.helpers import AgentTestCase, text, tool_call
from tools.builtin.memory import load_user_memory
from workspace.workspace import Workspace

ODD_TEXT = 'é 👋 "q" \\ \n\t\r\n \u2028 \x00 </tag> {} null'
NOT_UTF8 = '{"a": "é"}'.encode("latin-1")


def damage(good: bytes) -> dict[str, bytes]:
    """What a crash, a full disk or an editor leaves behind."""
    return {
        "empty": b"",
        "only spaces": b" \n",
        "half": good[: len(good) // 2],
        "the last byte is missing": good.rstrip()[:-1],
        "zeros": b"\0" * len(good),
        "another encoding": good.decode("utf-8").encode("utf-16"),
        "not UTF-8": NOT_UTF8,
        "a mark of the byte order": b"\xef\xbb\xbf" + good,
        "something behind it": good + b"}",
        "two files in one": good + good,
        "no JSON": b"hello",
        "null": b"null",
        "a list": b"[]",
        "a text": b'"x"',
        "a number": b"5",
        "an empty object": b"{}",
    }


class SessionFileTests(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.manager = PersistenceManager(self.config())
        self.file = self.manager.sessions_dir / "s.json"

    def conversation(self) -> Conversation:
        settings = self.config()
        return Conversation(settings, "SYSTEM", ResultStore(settings, "s"))

    def fill(self, conversation: Conversation) -> None:
        call = lambda n: {
            "id": f"c{n}", "type": "function",
            "function": {"name": "x", "arguments": json.dumps({"t": ODD_TEXT})},
        }
        conversation.add_user("old request")
        conversation.add_assistant("", [call(1)])
        conversation.add_result("c1", "old result", from_user=True)
        conversation.add_summary("what was before", 3)
        conversation.add_user(ODD_TEXT)
        conversation.add_note("[Harness] a note")
        conversation.add_assistant("I look", [call(2), call(3), call(4)])
        conversation.add_result("c3", ODD_TEXT, success=False)
        conversation.add_result("c2", "long " * 100, full="long " * 1_000)
        conversation._shorten(9, 0)
        conversation.add_assistant("broke off", [], finished=False)

    def snapshot(self) -> SessionSnapshot:
        conversation = self.conversation()
        self.fill(conversation)
        plan = Plan(
            goal="g", findings=[{"fact": ODD_TEXT, "place": "a.py:1"}], approach="a",
            steps=[{"title": "t", "check": "c"}], cases=[{"when": "w", "then": "t"}],
        )
        return SessionSnapshot(
            "s", datetime(2026, 1, 2, 3, 4, 5, 6), datetime(2026, 2, 3), 7,
            conversation.to_list(), TokenUsage(1, 2, 3, 4), plan.model_dump(),
        )

    def test_a_session_comes_back_as_it_was(self):
        saved = self.snapshot()
        self.manager.save_session(saved)
        read = self.manager.load_session("s")
        self.assertEqual(read, saved)
        self.assertEqual(Plan(**read.plan).model_dump(), saved.plan)

        # And it says the same to the model.
        before, after = self.conversation(), self.conversation()
        self.fill(before)
        after.load(read.log)
        self.assertEqual(after.log, before.log)
        shown = str(after.messages())
        for part in (CLEARED, INTERRUPTED, "what was before", "broke off"):
            self.assertIn(part, shown)
        self.assertEqual(
            [(m["role"], m.get("tool_call_id")) for m in after.messages()],
            [(m["role"], m.get("tool_call_id")) for m in before.messages()],
        )
        self.assertEqual(after.find_broken_rules(), before.find_broken_rules())

    def test_a_checkpoint_comes_back_as_it_was(self):
        saved = self.snapshot()
        id_ = self.manager.save_checkpoint(saved, "before: the/../refactor ä")
        self.assertRegex(id_, r"^s_\d{8}_\d{6}_before-the-refactor-ä$")
        self.assertEqual(self.manager.load_checkpoint(id_), saved)
        [listed] = self.manager.list_checkpoints()
        self.assertEqual((listed["checkpoint_id"], listed["turn_count"]), (id_, 7))

    def test_a_long_name_of_a_checkpoint_is_cut(self):
        id_ = self.manager.save_checkpoint(self.snapshot(), "x" * 80)
        self.assertRegex(id_, r"^s_\d{8}_\d{6}_x{50}$")

    def test_the_last_one_comes_first(self):
        for name, day in (("b", 2), ("c", 3), ("a", 1)):
            saved = replace(self.snapshot(), session_id=name, updated_at=datetime(2026, 5, day))
            self.manager.save_session(saved)
        listed = [one["session_id"] for one in self.manager.list_sessions()]
        self.assertEqual(listed, ["c", "b", "a"])

    def test_an_old_session_with_a_message_without_text(self):
        call = {"id": "1", "type": "function", "function": {"name": "x", "arguments": "{}"}}
        old = self.snapshot().to_dict()
        del old["log"]
        old["messages"] = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "1", "content": None},
        ]
        self.file.write_text(json.dumps(old), encoding="utf-8")
        conversation = self.conversation()
        conversation.load(self.manager.load_session("s").log)
        _, user, asked, answer = conversation.messages()
        self.assertEqual((user["content"], asked["tool_calls"]), ("go", [call]))
        self.assertEqual((answer["tool_call_id"], answer["content"]), ("1", ""))

    def assert_named(self, file: Path, load) -> None:
        with self.assertLogs("agent.persistence", "WARNING") as logs:
            self.assertIsNone(load())
        self.assertIn(str(file), logs.output[0])

    def test_a_damaged_file_is_named_and_the_others_stay(self):
        self.manager.save_session(self.snapshot())
        good = self.file.read_bytes()
        bad = self.manager.sessions_dir / "bad.json"
        for name, content in damage(good).items():
            with self.subTest(name):
                bad.write_bytes(content)
                self.assert_named(bad, lambda: self.manager.load_session("bad"))
                with self.assertLogs("agent.persistence", "WARNING"):
                    listed = self.manager.list_sessions()
                self.assertEqual([one["session_id"] for one in listed], ["s"])

    def test_a_file_that_was_cut_is_never_a_session(self):
        self.manager.save_session(self.snapshot())
        good = self.file.read_bytes()
        choose = random.Random(6)
        for place in {1, len(good) - 1, *choose.sample(range(1, len(good) - 1), 60)}:
            with self.subTest(good[:place][-20:]):
                self.file.write_bytes(good[:place])
                self.assert_named(self.file, lambda: self.manager.load_session("s"))

    def test_every_field_is_needed(self):
        good = json.loads(json.dumps(self.snapshot().to_dict()))
        for name in good:
            changes = {"missing": {k: v for k, v in good.items() if k != name}}
            if name in {"created_at", "updated_at"}:
                changes |= {"no date": {**good, name: "yesterday"}, "null": {**good, name: None}}
            if name == "total_usage":
                changes |= {"a list": {**good, name: [1]}, "unknown": {**good, name: {"x": 1}}}
            for what, content in changes.items():
                with self.subTest(name, what=what):
                    self.file.write_text(json.dumps(content), encoding="utf-8")
                    if name == "plan":  # older sessions have none
                        self.assertIsNone(self.manager.load_session("s").plan)
                    else:
                        self.assert_named(self.file, lambda: self.manager.load_session("s"))

    def test_a_field_of_a_later_version_does_no_harm(self):
        """Acceptable: what this version does not know at the top is left out."""
        good = self.snapshot()
        self.file.write_text(json.dumps({**good.to_dict(), "version": 9}), encoding="utf-8")
        self.assertEqual(self.manager.load_session("s"), good)

    def test_a_file_that_is_not_there_is_no_damage(self):
        with self.assertNoLogs("agent.persistence", "WARNING"):
            self.assertIsNone(self.manager.load_session("nowhere"))
            self.assertIsNone(self.manager.load_checkpoint("nowhere"))
            self.assertEqual(self.manager.list_sessions(), [])

    def test_a_plan_as_a_file(self):
        file = self.manager.save_plan("# Größe 👋")
        self.assertEqual(file.read_text("utf-8"), "# Größe 👋\n")
        self.assertEqual(self.manager.save_plan("second", file), file)
        self.assertEqual(file.read_text("utf-8"), "second\n")
        self.assertEqual(len(list(file.parent.iterdir())), 1)


class MemoryFileTests(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.file = self.data / "user_memory.json"

    async def use(self, action, **more):
        result = await self.invoke("memory", {"action": action, **more})
        self.assertTrue(result.success, result.error)
        return result.output

    async def test_it_comes_back_as_it_was(self):
        for key in ("a", "ä 👋", "with: colon"):
            await self.use("set", key=key, value=ODD_TEXT)
            self.assertIn(ODD_TEXT, await self.use("get", key=key))
        self.assertEqual(len(load_user_memory(self.config())["entries"]), 3)
        await self.use("delete", key="a")
        self.assertIn("not found", await self.use("get", key="a"))
        self.assertIn("2", await self.use("clear"))
        self.assertEqual(load_user_memory(self.config()), {"entries": {}})
        self.assertFalse((self.data / "user_memory.tmp").exists())

    async def test_a_damaged_file_is_not_lost(self):
        await self.use("set", key="a", value="b")
        good = self.file.read_bytes()
        kept = self.data / "user_memory.damaged.json"
        for name, content in damage(good).items():
            kept.unlink(missing_ok=True)
            self.file.write_bytes(content)
            with self.subTest(name):
                self.assertEqual(load_user_memory(self.config()), {"entries": {}})
                if content.strip():
                    self.assertEqual(kept.read_bytes(), content)
                    self.assertFalse(self.file.exists())
                else:
                    self.assertFalse(kept.exists())

    async def test_what_a_later_version_adds_stays(self):
        self.file.write_text('{"version": 9, "entries": {"a": "b"}}', encoding="utf-8")
        await self.use("set", key="c", value="d")
        saved = json.loads(self.file.read_text("utf-8"))
        self.assertEqual(saved, {"version": 9, "entries": {"a": "b", "c": "d"}})


class TrustFileTests(AgentTestCase):
    GUARDED = {"hooks": [{"name": ODD_TEXT}]}

    def is_trusted(self) -> bool:
        return trust.is_trusted(self.cwd, self.GUARDED)

    def test_it_comes_back_as_it_was(self):
        self.assertFalse(self.is_trusted())
        trust.trust(self.cwd, self.GUARDED)
        trust.trust(self.root, self.GUARDED)
        self.assertTrue(self.is_trusted())
        self.assertFalse(trust.is_trusted(self.cwd, {**self.GUARDED, "approval": "yolo"}))

    def test_no_damaged_file_trusts_anybody(self):
        trust.trust(self.cwd, self.GUARDED)
        good = trust.get_store().read_bytes()
        shapes = {"null", "a list", "a text", "a number", "an empty object"}
        for name, content in damage(good).items():
            with self.subTest(name):
                trust.get_store().write_bytes(content)
                if name in shapes:  # that they are not named is a fault
                    self.assertFalse(self.is_trusted())
                    continue
                with self.assertLogs("safety.trust", "WARNING") as logs:
                    self.assertFalse(self.is_trusted())
                self.assertIn("none is trusted", logs.output[0])

    def test_another_value_is_no_yes(self):
        trust.trust(self.cwd, self.GUARDED)
        known = json.loads(trust.get_store().read_text("utf-8"))
        for value in (True, None, "", 1, [], "yes"):
            with self.subTest(value):
                trust.get_store().write_text(json.dumps(dict.fromkeys(known, value)))
                self.assertFalse(self.is_trusted())


class IndexFileTests(AgentTestCase):
    """It can always be built again, so damage costs time and nothing else."""

    def setUp(self):
        super().setUp()
        (self.cwd / "a.py").write_text("class A:\n    def run(self):\n        pass\n")
        self.database = self.data / "index.db"

    def names(self) -> list[str]:
        found = CodeIndex(self.cwd, self.database).list_symbols()
        return [symbol.qualified_name for symbol in found["a.py"]]

    def test_it_comes_back_as_it_was(self):
        first = CodeIndex(self.cwd, self.database).list_symbols()
        with mock.patch("codeindex.indexer.parse_code", side_effect=AssertionError):
            self.assertEqual(CodeIndex(self.cwd, self.database).list_symbols(), first)
        self.assertEqual(self.names(), ["A", "A.run"])

    def test_damage_is_named_and_repaired(self):
        self.names()
        good = self.database.read_bytes()
        for name, content in {
            "half": good[: len(good) // 2],
            "the second page": good[:4096] + b"\xff" * 4096 + good[8192:],
            "text": b"hello" * 1_000,
        }.items():
            with self.subTest(name):
                self.database.write_bytes(content)
                with self.assertLogs("codeindex.indexer", "WARNING") as logs:
                    self.assertEqual(self.names(), ["A", "A.run"])
                self.assertIn("damaged", logs.output[0])
        self.database.write_bytes(b"")  # the same as none
        self.assertEqual(self.names(), ["A", "A.run"])

    def test_another_version_is_built_again(self):
        for version in (0, SCHEMA_VERSION - 1, SCHEMA_VERSION + 1, 999):
            with self.subTest(version):
                self.names()
                database = sqlite3.connect(self.database)
                database.execute("UPDATE symbols SET qualified_name = 'old'")
                database.execute(f"PRAGMA user_version = {version}")
                database.commit()
                database.close()
                self.assertEqual(self.names(), ["A", "A.run"])

    async def test_a_table_that_is_gone_is_said(self):
        """Acceptable: only a person who changes the file by hand gets there. The tool says
        what is wrong and what else can be used, each time."""
        await self.invoke("code_outline", {"path": "."})
        [database] = (self.data / "index").iterdir()
        connection = sqlite3.connect(database)
        connection.execute("DROP TABLE symbols")
        connection.commit()
        connection.close()
        for _ in range(2):
            result = await self.invoke("code_outline", {"path": "."})
            self.assertFalse(result.success)
            self.assertIn("no such table", result.error)


class TraceFileTests(AgentTestCase):
    def read(self) -> list[dict]:
        [file] = (self.data / "traces").glob("*.jsonl")
        content = file.read_bytes()
        self.assertTrue(content.endswith(b"\n"))
        return [json.loads(line) for line in content.decode("utf-8").split("\n")[:-1]]

    async def test_each_line_is_one_object_whatever_was_said(self):
        name = "a.txt"
        (self.cwd / name).write_bytes(ODD_TEXT.replace("\x00", "").encode("utf-8"))
        await self.run_agent([[tool_call("read_file", {"path": name})], [text(ODD_TEXT)]], ODD_TEXT)
        lines = self.read()
        self.assertEqual(lines[0]["message"], ODD_TEXT)
        self.assertEqual(lines[-1]["answer"], ODD_TEXT)
        self.assertEqual(
            [line["event"] for line in lines],
            ["run", "request", "reply", "tool", "request", "reply", "end"],
        )

    def test_what_is_no_json_is_written_as_text(self):
        trace = Trace(self.config(), "s" * 20)
        trace.write("x", path=Path("a"), when={1}, half="\ud800")
        [line] = self.read()
        self.assertEqual((line["path"], line["when"], line["half"]), ("a", "{1}", "\ud800"))

    def test_a_number_that_json_does_not_have(self):
        """Acceptable: Python writes NaN and reads it again. A stricter reader has to know."""
        Trace(self.config(), "s").write("reply", calls=[{"arguments": {"a": float("nan")}}])
        [line] = self.read()
        self.assertNotEqual(line["calls"][0]["arguments"]["a"], line["calls"][0]["arguments"]["a"])

    def test_the_key_in_every_form(self):
        """Also in arguments, which are JSON inside of JSON."""
        trace = Trace(self.config(model={"name": "m", "api_key": "nvapi-secret"}), "s")
        inner = json.dumps({"header": "Bearer nvapi-secret"})
        trace.write("reply", text="nvapi-secret", calls=[{"arguments": inner}], n={"nvapi-secret": 1})
        [file] = (self.data / "traces").glob("*.jsonl")
        self.assertNotIn("secret", file.read_text("utf-8"))
        self.assertEqual(self.read()[0]["text"], "[API key]")


class ResultFileTests(AgentTestCase):
    def test_everything_is_in_the_file(self):
        store = ResultStore(self.config(), "s")
        content = ODD_TEXT.replace("\r\n", "\n") + "x" * 100_000
        store.save(3, content)
        store.save(3, "the first one counts")
        self.assertEqual(store.get(3).read_bytes().decode("utf-8").replace("\r\n", "\n"), content)
        self.assertIsNone(store.get(4))
        first = store.get(3)
        store.start_again()
        self.assertIsNone(store.get(3))
        store.save(3, "of the next conversation")
        self.assertNotEqual(store.get(3), first)
        self.assertTrue(first.exists())

    def test_half_an_emoji_does_not_stop_it(self):
        store = ResultStore(self.config(), "s")
        store.save(0, "a\ud800b")
        self.assertEqual(store.get(0).read_text("utf-8"), "a?b")

    def test_a_full_disk_is_said(self):
        store = ResultStore(self.config(), "s")
        with (
            mock.patch.object(Path, "write_text", side_effect=OSError("disk full")),
            self.assertLogs("context.results", "WARNING") as logs,
        ):
            store.save(0, "x")
        self.assertIn("disk full", logs.output[0])
        self.assertIsNone(store.get(0))


class ArchiveTests(AgentTestCase):
    """The files of a checkpoint. More in tests/test_undo.py."""

    async def test_every_byte_comes_back(self):
        space = Workspace(self.config())
        self.addAsyncCleanup(space.close)
        files = {
            "a.txt": b"", "ä 👋/b c.txt": ODD_TEXT.encode("utf-8"),
            "raw.bin": bytes(range(256)) * 10, "latin.txt": NOT_UTF8,
        }
        for name, content in files.items():
            (self.cwd / name).parent.mkdir(exist_ok=True)
            (self.cwd / name).write_bytes(content)
        saved = self.data / "state.zip"
        space.save_files(saved)
        self.assertIsNone(space.plan_restore(saved))
        for name in files:
            (self.cwd / name).write_bytes(b"other")
        self.assertEqual(space.put_back(space.plan_restore(saved)), [])
        self.assertEqual({name: (self.cwd / name).read_bytes() for name in files}, files)


if __name__ == "__main__":
    unittest.main()
