"""Commands that go on while the agent works: servers, watchers, long builds."""

import asyncio
import os
from pathlib import Path
import random
import subprocess
import sys
import time
import unittest
from unittest import mock

from agent.agent import Agent
from config.config import ApprovalPolicy
from hooks.hook_system import HookSystem
from tests.helpers import AgentTestCase, FakeModel, text, tool_call
from tests.test_cli import CliTestCase
from tools.registry import create_default_registry
from workspace import background
from workspace.command import start_command
from workspace.workspace import Changed, Ran

ROOT = Path(__file__).resolve().parent.parent
# A failure names its seed. RANDOM_START=<seed> repeats it.
START = int(os.environ.get("RANDOM_START", 0))
PYTHON = f'"{Path(sys.executable).as_posix()}"'
SERVER = "import time\nprint('ready on 8000')\nfor n in range(600):\n    time.sleep(0.1)\n"


def is_alive(file: Path) -> bool:
    """Does the program that writes the time into this file still run?"""
    # A kill takes a moment to arrive, and a write that has begun is finished first.
    time.sleep(0.2)
    before = file.stat().st_mtime_ns
    time.sleep(0.6)
    return file.stat().st_mtime_ns != before


class BackgroundTestCase(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.settings = self.config()
        self.registry = create_default_registry(self.settings)
        self.space = self.registry.workspace
        self.space.open()
        self.addAsyncCleanup(self.space.close)
        # On a busy computer Python needs longer to start. The first output ends the wait.
        patch = mock.patch("workspace.background.FIRST_OUTPUT_SEC", 60)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, name, content):
        (self.cwd / name).write_text(content, encoding="utf-8")

    async def use(self, name, **params):
        hooks = HookSystem(self.settings)
        return await self.registry.invoke(name, params, self.cwd, hooks, None)

    async def start(self, code=SERVER, name="server.py"):
        self.write(name, code)
        return await self.use("shell", command=f"{PYTHON} {name}", background=True)

    async def look(self, id="bg1", **params):
        return (await self.use("background", id=id, **params)).to_model_output()

    def beat(self) -> str:
        """A program, with one more below it, that shows that it lives."""
        self.write(
            "child.py",
            "import time\nfor n in range(600):\n"
            "    open('../alive', 'w').write(str(n))\n    time.sleep(0.1)\n",
        )
        return (
            "import subprocess, sys\nprint('up')\n"
            "subprocess.run([sys.executable, 'child.py'])\n"
        )

    async def wait_for_beat(self) -> Path:
        return await self.wait_for_file(self.root / "alive")

    async def wait_for_file(self, file: Path) -> Path:
        for _ in range(300):
            if file.exists():
                return file
            await asyncio.sleep(0.1)
        self.fail(f"{file.name} was not made")


class LifeTests(BackgroundTestCase):
    async def test_it_comes_back_at_once_with_the_first_output(self):
        started = time.monotonic()
        shown = (await self.start()).to_model_output()
        self.assertLess(time.monotonic() - started, 20)
        self.assertIn("bg1", shown)
        self.assertIn("ready on 8000", shown)
        self.assertIn("still runs", shown)

    async def test_only_what_is_new_is_shown(self):
        await self.start("import time\nprint('one')\ntime.sleep(1.5)\nprint('two')\ntime.sleep(60)")
        shown = await self.look(wait_for="two", timeout=20)
        self.assertIn("two", shown)
        self.assertNotIn("one", shown)
        self.assertIn("nothing new", await self.look(timeout=0))

    async def test_waiting_ends_when_the_text_is_there(self):
        await self.start("import time\nprint('a')\ntime.sleep(1)\nprint('b')\ntime.sleep(60)")
        started = time.monotonic()
        self.assertIn("b", await self.look(wait_for="b", timeout=30))
        self.assertLess(time.monotonic() - started, 15)

    async def test_waiting_for_what_never_comes_ends_and_says_so(self):
        await self.start()
        shown = await self.look(wait_for="never", timeout=1)
        self.assertIn("'never' did not appear", shown)
        self.assertIn("still runs", shown)

    async def test_text_that_was_shown_before_is_not_waited_for(self):
        await self.start()
        started = time.monotonic()
        shown = await self.look(wait_for="ready on", timeout=30)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("ready on 8000", shown)

    async def test_waiting_ends_when_the_command_ends(self):
        await self.start("import time\nprint('a')\ntime.sleep(1)\nraise SystemExit(3)")
        shown = await self.look(wait_for="never", timeout=60)
        self.assertIn("exit code 3", shown)

    async def test_one_that_fails_at_once(self):
        result = await self.start("raise SystemExit('port in use')")
        self.assertFalse(result.success)
        self.assertIn("port in use", result.to_model_output())
        self.assertIn("exit code 1", result.to_model_output())

    async def test_stopping_ends_everything_it_started(self):
        await self.start(self.beat())
        alive = await self.wait_for_beat()
        self.assertTrue(is_alive(alive))
        self.assertIn("stopped", await self.look(stop=True))
        self.assertFalse(is_alive(alive))
        self.assertIn("stopped", await self.look(stop=True))

    async def test_nothing_escapes_a_stop_right_after_the_start(self):
        """Then the shell is about to start the real program, which got away sometimes."""
        code = "import sys, time\nfor n in range(200):\n    open(sys.argv[1], 'w').write(str(n))\n    time.sleep(0.02)\n"
        self.write("count.py", code)
        env = dict(os.environ)

        async def start_and_stop(number: int) -> None:
            command = f"{PYTHON} count.py {number}.txt"
            running = await start_command(command, self.cwd, env)
            await asyncio.sleep(number * 0.03)
            await running.stop()
            await running.close()

        await asyncio.gather(*(start_and_stop(number) for number in range(12)))
        files = [f for f in self.cwd.glob("*.txt")]
        before = [f.read_text() for f in files]
        await asyncio.sleep(0.5)
        self.assertEqual([f.read_text() for f in files], before)

    @unittest.skipUnless(sys.platform == "win32", "only Windows can promise this")
    async def test_it_ends_even_if_the_agent_is_killed(self):
        self.write("beat.py", self.beat())
        self.write(
            "agent.py",
            f"import asyncio, os, sys\nsys.path.insert(0, {str(ROOT)!r})\n"
            "from pathlib import Path\nfrom workspace.command import start_command\n"
            "async def main():\n"
            f"    await start_command({PYTHON + ' beat.py'!r}, Path.cwd(), dict(os.environ))\n"
            "    await asyncio.sleep(60)\nasyncio.run(main())\n",
        )
        agent = subprocess.Popen([sys.executable, "agent.py"], cwd=self.cwd)
        alive = await self.wait_for_beat()
        self.assertTrue(is_alive(alive))
        agent.kill()
        agent.wait()
        await asyncio.sleep(0.5)
        self.assertFalse(is_alive(alive))

    async def test_the_end_of_the_session_stops_it(self):
        await self.start(self.beat())
        alive = await self.wait_for_beat()
        await self.space.close()
        self.assertFalse(is_alive(alive))

    async def test_unknown_ids_and_too_many(self):
        self.assertIn("no background command", await self.look("bg9"))
        await self.start()
        self.assertIn("bg1", await self.look("bg9"))
        with mock.patch.object(background, "MAX_RUNNING", 1):
            result = await self.start()
        self.assertFalse(result.success)
        self.assertIn("bg1", result.error)

    async def test_endless_output_does_not_fill_the_memory(self):
        with mock.patch("workspace.command.MAX_CAPTURED_BYTES", 20_000):
            await self.start("import time\nfor _ in range(300): print('x' * 999)\nprint('LAST')\ntime.sleep(60)")
            shown = await self.look(wait_for="LAST", timeout=20)
        self.assertLess(len(shown), 25_000)

    async def test_a_command_that_goes_on_is_told_about_background(self):
        self.write("server.py", SERVER)
        result = await self.use("shell", command=f"{PYTHON} server.py", timeout=2)
        self.assertIn("background", result.to_model_output())


    async def test_ctrl_c_while_it_starts_stops_it(self):
        self.write("server.py", self.beat().replace("print('up')", "pass"))
        work = asyncio.create_task(
            self.use("shell", command=f"{PYTHON} server.py", background=True)
        )
        alive = await self.wait_for_beat()
        self.assertFalse(work.done())
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertEqual(self.space.background.running, [])
        self.assertFalse(is_alive(alive))


class LeftBehindTests(BackgroundTestCase):
    """Models start servers with `&`, as they learned it. Nobody saw what went on then."""

    async def leave(self, end=" > out.txt 2>&1 &") -> str:
        self.write("server.py", self.beat())
        result = await self.use("shell", command=f"{PYTHON} server.py{end}")
        self.assertTrue(result.success)
        return result.to_model_output()

    async def test_the_model_can_stop_it(self):
        self.assertIn("bg1", await self.leave())
        alive = await self.wait_for_beat()
        self.assertTrue(is_alive(alive))
        self.assertIn("still runs", await self.look(timeout=0))
        self.assertIn("stopped", await self.look(stop=True))
        self.assertFalse(is_alive(alive))

    async def test_the_end_of_the_session_stops_it(self):
        await self.leave(end=" &")  # it still holds the output
        alive = await self.wait_for_beat()
        await self.space.close()
        self.assertFalse(is_alive(alive))

    async def test_a_command_that_ends_what_it_started_leaves_nothing(self):
        self.write("server.py", self.beat())
        for end in (" & sleep 1; kill %1", ""):
            code = "server.py" if end else "-c 'print(1)'"
            result = await self.use("shell", command=f"{PYTHON} {code} > out.txt{end}")
            if not end:
                self.assertNotIn("bg", result.to_model_output())
        await self.space.close()
        if (self.root / "alive").exists():
            self.assertFalse(is_alive(self.root / "alive"))

    async def test_nobody_is_told_when_it_ends_by_itself(self):
        command = f"{PYTHON} -c 'import time; time.sleep(1.5)' > out.txt &"
        self.assertIn("bg1", (await self.use("shell", command=command)).to_model_output())
        await asyncio.sleep(2)
        self.assertEqual((await self.space.take_ended())[0], [])
        self.assertEqual(self.space.background.running, [])


class RandomTests(BackgroundTestCase):
    WRITER = (
        "import sys, time\nname = sys.argv[1]\nfor n in range(40):\n"
        "    open(name, 'w').write(f'{name} {n}')\n    print(n)\n    time.sleep(0.05)\n"
    )

    async def test_whatever_happens_undo_brings_back_the_start(self):
        """Nobody but the agent works here, so everything must be taken back."""
        with mock.patch.object(background, "FIRST_OUTPUT_SEC", 0.2):
            for seed in range(START, START + 5):
                with self.subTest(seed):
                    await self.play(random.Random(seed))

    async def play(self, chance: random.Random) -> None:
        self.write("writer.py", self.WRITER)
        self.write("a.txt", "START")
        before = self.read_all()
        started = 0
        for number in range(3):
            self.space.begin_request(f"request {number}")
            for _ in range(chance.randint(2, 4)):
                action = chance.choice(["start", "start", "look", "stop", "edit", "shell"])
                name = f"{chance.choice('abc')}.txt"
                ids = [c.id for c in self.space.background.running]
                if action == "start" and started < 4:
                    started += 1
                    command = f"{PYTHON} writer.py {name}"
                    await self.use("shell", command=command, background=True)
                elif action in {"look", "stop"} and ids:
                    await self.look(chance.choice(ids), timeout=0.1, stop=action == "stop")
                elif action == "edit":
                    path = self.cwd / f"mine{number}.txt"
                    await self.use("write_file", path=path.name, content=str(chance.random()))
                elif action == "shell":
                    await self.use("shell", command=f"echo x >> {name}")
            self.space.finish_request()
            for command in self.space.background.running:
                await self.space.stop(command.id)
        while plan := self.space.plan_undo():
            self.assertEqual(self.space.put_back(plan), [])
        self.assertEqual(self.read_all(), before)

    def read_all(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.cwd.iterdir() if p.is_file()}


class FactTests(BackgroundTestCase):
    WRITES = "import time\nopen('made.py', 'w').write('x = 1')\nprint('made')\ntime.sleep(60)"

    async def test_what_it_changed_is_seen_and_can_be_undone(self):
        self.space.begin_request("go")
        self.assertIn("made.py", (await self.start(self.WRITES)).to_model_output())
        plan = self.space.plan_undo()
        self.assertIn(self.cwd / "made.py", plan.files)

    async def test_what_it_did_until_the_end_of_the_request_counts(self):
        self.space.begin_request("go")
        await self.start("import time\nprint(1)\ntime.sleep(1)\nopen('late.txt', 'w')\ntime.sleep(60)")
        await self.wait_for_file(self.cwd / "late.txt")
        self.space.finish_request()
        self.space.begin_request("next")
        self.assertIn(self.cwd / "late.txt", self.space.plan_undo().files)

    async def test_what_nobody_looked_at_is_not_lost_when_others_change_it(self):
        """A busy computer made this happen in the random runs."""
        code = "import time\nprint(1)\ntime.sleep({})\nopen('a.txt', 'w').write('B')\ntime.sleep(60)"
        for number, (tool, params) in enumerate(
            [
                ("shell", {"command": "echo x >> a.txt"}),
                ("write_file", {"path": "a.txt", "content": "mine"}),
            ]
        ):
            with self.subTest(tool):
                self.write("a.txt", "START")
                self.space.begin_request("go")
                await self.start(code.format(1))
                for _ in range(100):
                    if (self.cwd / "a.txt").read_text() == "B":
                        break
                    await asyncio.sleep(0.1)
                if tool == "write_file":
                    await self.use("read_file", path="a.txt")
                result = await self.use(tool, **params)
                self.assertTrue(result.success, result.error)
                self.assertNotEqual((self.cwd / "a.txt").read_text(), "B")
                await self.look(f"bg{number + 1}", stop=True)
                self.space.put_back(self.space.plan_undo())
                self.assertEqual((self.cwd / "a.txt").read_text(), "START")

    async def test_a_file_it_made_is_gone_after_undo_also_if_a_tool_changed_it(self):
        self.space.begin_request("go")
        await self.start("import time\nprint(1)\ntime.sleep(1)\nopen('new.txt', 'w').write('B')\ntime.sleep(60)")
        await self.wait_for_file(self.cwd / "new.txt")
        await asyncio.sleep(0.5)  # it is there a moment before its content
        await self.use("read_file", path="new.txt")
        result = await self.use("write_file", path="new.txt", content="mine")
        self.assertTrue(result.success, result.error)
        self.space.put_back(self.space.plan_undo())
        self.assertFalse((self.cwd / "new.txt").exists())

    async def test_the_change_of_a_tool_is_not_blamed_on_it(self):
        await self.start()
        await self.use("write_file", path="mine.py", content="x = 1")
        count = len(self.space.facts)
        self.assertNotIn("mine.py", await self.look(timeout=0))
        self.assertEqual(len(self.space.facts), count)

    async def test_what_the_user_changes_between_two_requests_is_not_undone(self):
        self.space.begin_request("first")
        await self.start()
        self.write("of_the_user.py", "x = 1")
        self.space.begin_request("second")
        self.assertNotIn("of_the_user.py", await self.look(timeout=0))
        self.assertIsNone(self.space.plan_undo())

    async def test_a_check_counts_only_if_nothing_changed_since_it_began(self):
        patcher = mock.patch.object(background, "FIRST_OUTPUT_SEC", 0.1)
        patcher.start()
        self.addCleanup(patcher.stop)
        slow = "import time\ntime.sleep(3)\nprint('OK')"
        await self.start(slow)
        await self.look(wait_for="OK", timeout=20)
        await self.look(timeout=5)
        self.assertEqual([type(f) for f in self.space.facts], [Ran])

        await self.start(slow)
        await self.use("write_file", path="new.py", content="x = 1")
        await self.look("bg2", wait_for="OK", timeout=20)
        await self.look("bg2", timeout=5)
        self.assertEqual([type(f) for f in self.space.facts], [Ran, Changed])


class RunTests(BackgroundTestCase):
    def shell(self, name="server.py", id="s"):
        arguments = {"command": f"{PYTHON} {name}", "background": True}
        return [tool_call("shell", arguments, id=id)]

    async def talk(self, *replies, approval=ApprovalPolicy.YOLO):
        self.model = FakeModel(list(replies))
        async with Agent(self.config(approval=approval), lambda _: False) as agent:
            agent.session.client._client = self.model
            return [event async for event in agent.run("Do it")]

    async def test_the_model_hears_that_it_ended(self):
        self.write("server.py", "import time\nprint('up')\ntime.sleep(2)\nraise SystemExit('crash!')")
        wait = [tool_call("shell", {"command": f"{PYTHON} -c 'import time; time.sleep(4)'"}, id="w")]
        list_dir = [tool_call("list_dir", id="l")]
        await self.talk(self.shell(), wait, list_dir, [text("Done")])
        sent = [r["messages"][-1]["content"] for r in self.model.requests]
        self.assertIn("bg1", sent[2])
        self.assertIn("crash!", sent[2])
        self.assertIn("exit code 1", sent[2])
        shown = "\n".join(m.get("content") or "" for m in self.model.requests[3]["messages"])
        self.assertEqual(shown.count("crash!"), 1)

    async def test_it_needs_the_same_permission_as_any_command(self):
        self.write("server.py", self.beat())
        await self.talk(self.shell(), [text("Done")], approval=ApprovalPolicy.ON_REQUEST)
        self.assertIn("rejected", self.model.requests[1]["messages"][-1]["content"])
        self.assertFalse((self.root / "alive").exists())

    async def test_the_end_of_the_agent_stops_it(self):
        self.write("server.py", self.beat())
        wait = [tool_call("background", {"id": "bg1", "timeout": 3, "wait_for": "x"}, id="w")]
        await self.talk(self.shell(), wait, [text("Done")])
        alive = await self.wait_for_beat()
        self.assertFalse(is_alive(alive))


class ScreenTests(CliTestCase):
    async def test_the_user_sees_it_and_can_stop_it(self):
        self.settings.approval = ApprovalPolicy.YOLO
        (self.cwd / "server.py").write_text(SERVER, encoding="utf-8")
        call = tool_call("shell", {"command": f"{PYTHON} server.py", "background": True})
        agent = await self.start([call], [text("It runs")])
        await self.cli._process_message("start the server")
        self.assertIn("Still running: bg1", self.output.getvalue())
        await self.cli._handle_command("/stop")
        self.assertEqual(agent.session.tool_registry.workspace.background.running, [])
        await self.cli._handle_command("/stop")
        self.assertIn("Nothing is running", self.output.getvalue())

    async def test_clear_and_resume_stop_it(self):
        self.settings.approval = ApprovalPolicy.YOLO
        (self.cwd / "server.py").write_text(SERVER, encoding="utf-8")
        call = lambda: tool_call("shell", {"command": f"{PYTHON} server.py", "background": True})
        agent = await self.start([call()], [text("a")], [call()], [text("b")])
        await self.cli._process_message("start")
        space = agent.session.tool_registry.workspace
        await self.cli._handle_command("/clear")
        self.assertEqual(space.background.running, [])
        await self.cli._process_message("start")
        self.assertEqual(len(space.background.running), 1)
        await self.cli._handle_command("/save")
        await self.cli._handle_command(f"/resume {agent.session.session_id}")
        self.assertEqual(space.background.running, [])
