"""Taking back what the agent did to the files: /undo, and /restore of a checkpoint."""

import asyncio
import os
import random
import sys
from unittest import mock

from safety.effects import Effects
from tests.helpers import text, tool_call
from tests.test_cli import CliTestCase
from tests.test_workspace import PYTHON, SessionTestCase
from tools.base import Tool, ToolKind, ToolResult
from workspace import history
from workspace.workspace import Workspace


class UndoTestCase(SessionTestCase):
    def setUp(self):
        super().setUp()
        self.workspace = self.registry.workspace
        self.addCleanup(self.workspace.close)
        self.workspace.begin_request("first")

    def names(self, files) -> list[str]:
        return sorted(path.relative_to(self.workspace.root).as_posix() for path in files)


class UndoTests(UndoTestCase):
    async def test_edits_new_files_and_deleted_files_come_back(self):
        (self.cwd / "a.txt").write_bytes(b"one\r\ntwo\r\n")
        (self.cwd / "gone.bin").write_bytes(b"\0\xff\r\n")
        await self.use("read_file", path="a.txt")
        await self.use("edit", path="a.txt", old_string="one", new_string="1")
        await self.use("edit", path="a.txt", old_string="two", new_string="2")
        await self.use("write_file", path="new/b.txt", content="new")
        command = f"{PYTHON} -c \"import os; os.remove('gone.bin'); open('c.txt', 'w').close()\""
        ran = await self.use("shell", command=command)
        self.assertTrue(ran.success, ran.error)

        plan = self.workspace.plan_undo()
        self.assertEqual(plan.request, "first")
        self.assertEqual(
            self.names(plan.files), ["a.txt", "c.txt", "gone.bin", "new/b.txt"]
        )
        self.assertFalse(plan.changed_since or plan.lost)
        self.assertEqual(self.workspace.put_back(plan), [])

        self.assertEqual((self.cwd / "a.txt").read_bytes(), b"one\r\ntwo\r\n")
        self.assertEqual((self.cwd / "gone.bin").read_bytes(), b"\0\xff\r\n")
        self.assertFalse((self.cwd / "new/b.txt").exists())
        self.assertFalse((self.cwd / "c.txt").exists())
        self.assertIsNone(self.workspace.plan_undo())

    async def test_one_request_after_the_other(self):
        await self.use("write_file", path="a.txt", content="1")
        self.workspace.begin_request("second")
        await self.use("write_file", path="a.txt", content="2")
        self.workspace.begin_request("only a question")

        plan = self.workspace.plan_undo()
        self.assertEqual(plan.request, "second")
        self.workspace.put_back(plan)
        self.assertEqual(self.content("a.txt"), "1")
        self.workspace.put_back(self.workspace.plan_undo())
        self.assertFalse((self.cwd / "a.txt").exists())

    async def test_what_the_user_changed_since_is_named(self):
        await self.use("write_file", path="a.txt", content="1")
        await self.use("write_file", path="b.txt", content="1")
        self.write("a.txt", "mine")
        plan = self.workspace.plan_undo()
        self.assertEqual(self.names(plan.changed_since), ["a.txt"])

    async def test_what_the_user_changed_in_between_is_named(self):
        await self.use("write_file", path="a.txt", content="1")
        self.write("a.txt", "mine")
        await self.use("read_file", path="a.txt")
        await self.use("edit", path="a.txt", old_string="mine", new_string="yours")
        plan = self.workspace.plan_undo()
        self.assertEqual(self.names(plan.changed_since), ["a.txt"])

    async def test_no_change_in_the_end_is_nothing_to_undo(self):
        await self.use("write_file", path="a.txt", content="1")
        await self.use("shell", command=f"{PYTHON} -c \"import os; os.remove('a.txt')\"")
        self.assertIsNone(self.workspace.plan_undo())

    async def test_a_file_that_was_not_kept_is_named_and_not_touched(self):
        self.write("big.txt", "x" * 100)
        with mock.patch.object(history, "MAX_FILE_BYTES", 50):
            await self.use(
                "shell", command=f"{PYTHON} -c \"open('big.txt', 'w').write('y')\""
            )
            await self.use("write_file", path="a.txt", content="1")
            plan = self.workspace.plan_undo()
            self.assertEqual(self.names(plan.lost), ["big.txt"])
            self.assertEqual(self.names(plan.files), ["a.txt"])
            self.workspace.put_back(plan)
        self.assertEqual(self.content("big.txt"), "y")

    async def test_all_that_is_kept_has_a_limit(self):
        for number in range(5):
            self.write(f"{number}.txt", str(number) * 40)
        code = "[open(f'{n}.txt', 'w').close() for n in range(5)]"
        with mock.patch.object(history, "MAX_BYTES", 100):
            await self.use("shell", command=f'{PYTHON} -c "{code}"')
        plan = self.workspace.plan_undo()
        self.assertEqual((len(plan.files), len(plan.lost)), (2, 3))

    async def test_a_command_that_was_interrupted_can_be_undone(self):
        self.write("a.txt", "before")
        code = "import time; open('a.txt', 'w').write('half'); time.sleep(60)"
        work = asyncio.create_task(self.use("shell", command=f'{PYTHON} -c "{code}"'))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if self.content("a.txt") == "half":
                break
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.workspace.put_back(self.workspace.plan_undo())
        self.assertEqual(self.content("a.txt"), "before")

    async def test_a_file_that_cannot_be_written_stays_to_be_undone(self):
        await self.use("write_file", path="a.txt", content="1")
        self.workspace.begin_request("second")
        await self.use("write_file", path="a.txt", content="2")
        with mock.patch("pathlib.Path.write_bytes", side_effect=PermissionError("locked")):
            failed = self.workspace.put_back(self.workspace.plan_undo())
        self.assertIn("locked", failed[0])
        self.assertEqual(self.workspace.plan_undo().request, "second")

    async def test_scratch_files_do_not_count(self):
        self.workspace.open()
        file = self.workspace.scratch / "try.py"
        await self.use("write_file", path=str(file), content="1")
        self.assertIsNone(self.workspace.plan_undo())

    async def test_the_model_must_read_again(self):
        self.write("a.txt", "one")
        await self.use("read_file", path="a.txt")
        await self.use("edit", path="a.txt", old_string="one", new_string="two")
        self.workspace.put_back(self.workspace.plan_undo())
        refused = await self.use("edit", path="a.txt", old_string="one", new_string="3")
        self.assertIn("changed since", refused.error)

    async def test_a_syntax_error_is_gone_with_its_change(self):
        self.write("a.py", "x = 1\n")
        await self.use("read_file", path="a.py")
        await self.use("edit", path="a.py", old_string="x = 1", new_string="x = (")
        self.assertIn("a.py", self.workspace.broken)
        self.workspace.put_back(self.workspace.plan_undo())
        self.assertEqual(self.workspace.broken, {})

    async def test_changes_of_a_sub_agent_belong_to_the_request(self):
        child = Workspace(self.settings)
        self.workspace.share_history(child)
        child.begin_request("task of the sub-agent")
        child.write(self.cwd / "a.txt", "1")
        await child.close()
        plan = self.workspace.plan_undo()
        self.assertEqual((plan.request, self.names(plan.files)), ("first", ["a.txt"]))
        self.workspace.put_back(plan)
        self.assertFalse((self.cwd / "a.txt").exists())

    async def test_a_custom_tool_that_writes_by_itself(self):
        self.write("a.txt", "before")
        path = self.cwd / "a.txt"

        class Own(Tool):
            name = "own"
            description = "writes"
            kind = ToolKind.WRITE
            schema = {"type": "object", "properties": {}}

            def effects(self, params, cwd):
                return Effects(writes=(path,))

            async def execute(self, invocation):
                path.write_text("after", encoding="utf-8")
                return ToolResult.success_result("ok")

        self.registry.register(Own(self.settings))
        await self.use("own")
        self.workspace.put_back(self.workspace.plan_undo())
        self.assertEqual(self.content("a.txt"), "before")

    async def test_unwatched_commands_are_said(self):
        with mock.patch("workspace.workspace.MAX_WATCHED_FILES", 0):
            self.write("a.txt", "1")
            await self.use("shell", command="echo hi")
        await self.use("write_file", path="b.txt", content="1")
        self.assertTrue(self.workspace.plan_undo().unwatched)

    async def test_nothing_is_left_on_the_disk(self):
        await self.use("write_file", path="a.txt", content="1")
        self.write("a.txt", "2")
        await self.use("shell", command="echo hi")
        await self.workspace.close()
        folder = self.data / "undo"
        self.assertEqual(list(folder.iterdir()) if folder.exists() else [], [])

    if sys.platform != "win32":

        async def test_a_deleted_script_can_still_be_run(self):
            self.write("run.sh", "echo hi")
            os.chmod(self.cwd / "run.sh", 0o755)
            await self.use("shell", command="rm run.sh")
            self.workspace.put_back(self.workspace.plan_undo())
            self.assertEqual((self.cwd / "run.sh").stat().st_mode & 0o777, 0o755)


class RandomUndoTests(UndoTestCase):
    """Whatever the agent did: after every undo the files are as before that request."""

    def read_all(self) -> dict[str, bytes]:
        files = [file for file in self.cwd.rglob("*") if file.is_file()]
        return {f.relative_to(self.cwd).as_posix(): f.read_bytes() for f in files}

    async def disturb(self, chance: random.Random, interrupt: bool) -> None:
        """What a command may do."""
        for _ in range(chance.randint(0, 3)):
            file = self.cwd / chance.choice(["a", "b", "dir/c", "dir/d"])
            file.parent.mkdir(exist_ok=True)
            if file.exists() and chance.random() < 0.4:
                file.unlink()
            else:
                file.write_bytes(chance.randbytes(chance.choice([0, 1, 5000])))
        if interrupt:
            raise asyncio.CancelledError

    # Starting git hundreds of times would take most of the time.
    @mock.patch("utils.files._ask_git", return_value=[])
    async def test_random_requests(self, _):
        for seed in range(40):
            with self.subTest(seed=seed):
                chance = random.Random(seed)
                before = []
                for number in range(4):
                    before.append(self.read_all())
                    self.workspace.begin_request(str(number))
                    for _ in range(chance.randint(0, 4)):
                        if chance.random() < 0.4:
                            path = self.cwd / chance.choice(["a", "dir/c", "new/e"])
                            self.workspace.write(path, str(chance.random()))
                            continue
                        work = self.disturb(chance, chance.random() < 0.2)
                        try:
                            await self.workspace.watch(work)
                        except asyncio.CancelledError:
                            pass
                while plan := self.workspace.plan_undo():
                    self.assertFalse(plan.changed_since or plan.lost)
                    self.assertEqual(self.workspace.put_back(plan), [])
                    self.assertEqual(self.read_all(), before[int(plan.request)])
                self.assertEqual(self.read_all(), before[0])


class SavedFilesTests(UndoTestCase):
    def setUp(self):
        super().setUp()
        self.saved = self.data / "state.zip"

    async def test_saved_files_come_back_and_that_can_be_undone(self):
        self.write("a.txt", "one")
        self.write("dir/b.txt", "two")
        self.workspace.save_files(self.saved)
        self.write("a.txt", "changed")
        os.remove(self.cwd / "dir/b.txt")
        self.write("later.txt", "mine")

        plan = self.workspace.plan_restore(self.saved)
        self.assertEqual(self.names(plan.files), ["a.txt", "dir/b.txt", "later.txt"])
        self.assertEqual(self.workspace.put_back(plan), [])
        self.assertEqual(self.content("a.txt"), "one")
        self.assertEqual(self.content("dir/b.txt"), "two")
        self.assertFalse((self.cwd / "later.txt").exists())
        self.assertIsNone(self.workspace.plan_restore(self.saved))

        self.workspace.put_back(self.workspace.plan_undo())
        self.assertEqual(self.content("a.txt"), "changed")
        self.assertEqual(self.content("later.txt"), "mine")
        self.assertFalse((self.cwd / "dir/b.txt").exists())

    async def test_a_file_too_big_to_save_is_not_deleted(self):
        self.write("big.txt", "x" * 100)
        with mock.patch.object(history, "MAX_FILE_BYTES", 50):
            self.workspace.save_files(self.saved)
        self.assertIsNone(self.workspace.plan_restore(self.saved))

    async def test_what_cannot_be_kept_now_is_not_overwritten(self):
        self.write("a.txt", "small")
        self.workspace.save_files(self.saved)
        self.write("a.txt", "x" * 100)
        self.write("new.txt", "x" * 100)
        with mock.patch.object(history, "MAX_FILE_BYTES", 50):
            plan = self.workspace.plan_restore(self.saved)
        self.assertEqual(self.names(plan.lost), ["a.txt", "new.txt"])
        self.assertEqual(self.names(plan.files), [])

    async def test_files_of_another_project_are_refused(self):
        self.write("a.txt", "one")
        self.workspace.save_files(self.saved)
        other = self.workspace.root / "other"
        other.mkdir()
        self.workspace.root = other
        with self.assertRaisesRegex(ValueError, "another project"):
            self.workspace.plan_restore(self.saved)


class CommandTests(CliTestCase):
    async def run_command(self, command: str, answer: bool = True) -> str:
        start = len(self.output.getvalue())
        with mock.patch.object(self.cli, "_confirm", return_value=answer) as confirm:
            self.assertTrue(await self.cli._handle_command(command))
        self.asked = confirm.called
        return self.output.getvalue()[start:]

    def make_file(self, name="a.txt"):
        return [tool_call("write_file", {"path": name, "content": "new"})]

    async def test_undo(self):
        agent = await self.start(self.make_file(), [text("Done")], [text("Ok")])
        await self.cli._process_message("make a file")
        self.assertTrue((self.cwd / "a.txt").exists())

        output = await self.run_command("/undo", answer=False)
        self.assertIn("make a file", output)
        self.assertTrue((self.cwd / "a.txt").exists())

        self.assertIn("a.txt", await self.run_command("/undo"))
        self.assertFalse((self.cwd / "a.txt").exists())

        self.assertIn("Nothing to undo", await self.run_command("/undo"))
        self.assertFalse(self.asked)

        # The model hears about it, or it would believe that its work is still there.
        await self.cli._process_message("and now?")
        self.assertIn("took back", str(self.model.requests[-1]["messages"]))
        self.assertEqual(agent.session.conversation.find_broken_rules(), [])

    async def test_undo_warns_of_own_changes(self):
        await self.start(self.make_file(), [text("Done")])
        await self.cli._process_message("make a file")
        (self.cwd / "a.txt").write_text("mine", encoding="utf-8")
        self.assertIn("changed since", await self.run_command("/undo", answer=False))

    async def test_restore_brings_files_back_if_wanted(self):
        await self.start(self.make_file(), [text("Done")])
        (self.cwd / "old.txt").write_text("old", encoding="utf-8")
        checkpoint_id = (await self.run_command("/checkpoint")).split()[-1]
        await self.cli._process_message("make a file")

        await self.run_command(f"/restore {checkpoint_id}", answer=False)
        self.assertTrue((self.cwd / "a.txt").exists())
        await self.run_command(f"/restore {checkpoint_id}")
        self.assertFalse((self.cwd / "a.txt").exists())
        self.assertTrue((self.cwd / "old.txt").exists())
        await self.run_command(f"/restore {checkpoint_id}")
        self.assertFalse(self.asked)

        await self.run_command("/undo")
        self.assertTrue((self.cwd / "a.txt").exists())

    async def test_undo_still_works_after_resume(self):
        agent = await self.start(self.make_file(), [text("Done")])
        await self.cli._process_message("make a file")
        await self.run_command("/save")
        await self.run_command(f"/resume {agent.session.session_id}")
        await self.run_command("/undo")
        self.assertFalse((self.cwd / "a.txt").exists())

    async def test_a_checkpoint_that_cannot_be_saved_leaves_nothing(self):
        await self.start()
        (self.cwd / "a.txt").write_text("1", encoding="utf-8")
        with mock.patch("zipfile.ZipFile.writestr", side_effect=OSError("disk full")):
            output = await self.run_command("/checkpoint")
        self.assertIn("disk full", output)
        self.assertEqual(list((self.data / "checkpoints").glob("*.zip")), [])

    async def test_a_checkpoint_without_files_still_works(self):
        await self.start()
        checkpoint_id = (await self.run_command("/checkpoint")).split()[-1]
        (self.data / "checkpoints" / f"{checkpoint_id}.zip").unlink()
        self.assertIn(checkpoint_id, await self.run_command(f"/restore {checkpoint_id}"))
        self.assertFalse(self.asked)

    async def test_the_scratch_folder_of_the_old_session_is_removed(self):
        agent = await self.start()
        scratch = agent.session.tool_registry.workspace.scratch
        self.assertTrue(scratch.exists())
        await self.run_command("/save")
        await self.run_command(f"/resume {agent.session.session_id}")
        self.assertFalse(scratch.exists())
