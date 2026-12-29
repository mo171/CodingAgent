"""Every fault the harness once had, as a test that says how it must behave.

A fault that is known but not fixed yet is marked with @open_fault from tests/helpers.py,
and the number is the step that ends it. `python -m unittest tests.test_faults -v` lists them. With SHOW_OPEN_FAULTS=1 in
the environment they fail and show why.

A new fault is added here first. These tests use only what the agent does as seen from
outside (requests, results, files), so a new design inside does not change them.
"""

import asyncio
import contextlib
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock
import zipfile

import click.testing
import httpx
import openai
from pydantic import BaseModel

from agent.agent import Agent
from agent.events import AgentEventType
from agent.persistence import PersistenceManager
from client.llm_client import LLMClient
from config.config import HookConfig, HookTrigger, ModelConfig, load_env_file
from config.loader import load_config
from context.conversation import Conversation
from hooks.hook_system import HookSystem
import main
from safety import trust
from safety.approval import ApprovalManager
from tests.helpers import (
    AgentTestCase,
    FakeModel,
    WireModel,
    finish,
    full_response,
    open_fault,
    text,
    to_chunk,
    to_stream,
    tool_call,
    usage,
)
from tests.test_cli import CliTestCase
from tools.base import Tool, ToolInvocation, ToolResult
from tools.builtin.list_dir import ListDirTool
from tools.builtin.read_file import ReadFileTool
from tools.builtin.shell import ShellTool
from tools.check_case import CaseList, CaseShellTool
from tools.mcp.client import MCPToolInfo
from tools.mcp.mcp_tool import MCPTool
from tools.registry import create_default_registry
from tools.subagents import SubagentDefinition, SubagentTool
from utils.errors import ConfigError
from utils.text import count_tokens
import workspace.command
from workspace.command import get_shell

REQUEST = httpx.Request("POST", "http://model.test")
# More than any of these tasks needs, and far fewer than max_turns.
FEW_REQUESTS = 10


def is_summary(request) -> bool:
    """Only the request for a summary comes without tools."""
    return "tools" not in request


def main_requests(model) -> list[dict]:
    return [request for request in model.requests if not is_summary(request)]


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def script(*replies, summary="SUMMARY"):
    """Gives the replies in order and then repeats the last one."""
    left = list(replies)

    def answer(request):
        if is_summary(request):
            return full_response(summary)
        return left.pop(0) if len(left) > 1 else left[0]

    return answer


def read(name: str, *more):
    return [tool_call("read_file", {"path": name}), *more]


class FaultTestCase(AgentTestCase):
    def write(self, name: str, content: str) -> None:
        file = self.cwd / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def small_window(self, tokens: int = 20_000, **settings):
        model = ModelConfig(name="test/model", context_window=tokens)
        return self.config(model=model, **settings)

    def answer_of(self, events) -> str | None:
        self.assertEqual(events[-1].type, AgentEventType.AGENT_END)
        return events[-1].data["response"]

    def tool_results(self, messages) -> list[str]:
        return [m["content"] for m in messages if m["role"] == "tool"]


class RunFaults(FaultTestCase):
    """A run ends, or goes on, only because somebody decided it."""

    async def test_01_a_reply_that_was_cut_off_is_continued(self):
        _, model, _ = await self.run_agent(
            script([text("I will now change the fi"), finish("length")], [text("Done")])
        )
        self.assertEqual(len(model.requests), 2, "the cut-off reply ended the run")

    async def test_02_an_empty_reply_is_tried_again(self):
        events, _, _ = await self.run_agent(script([finish("stop")], [text("Done")]))
        self.assertEqual(self.answer_of(events), "Done", "it ended without an answer")

    async def test_03_an_error_inside_the_stream_is_tried_again(self):
        error = openai.APIError("Provider returned error", REQUEST, body={"code": 502})
        events, _, _ = await self.run_agent(script([error], [text("Done")]))
        self.assertEqual(self.answer_of(events), "Done", "the error ended the run")

    async def test_04_a_request_that_is_too_long_is_shortened(self):
        for number in range(8):
            self.write(f"{number}.txt", f"{number} some words\n" * 1_000)
        replies = script(*[read(f"{n}.txt") for n in range(8)], [text("Done")])

        def answer(request):
            # The real limit is far below the one in the settings.
            if len(dump(request["messages"])) > 80_000:
                response = httpx.Response(400, request=REQUEST)
                body = {"code": "context_length_exceeded"}
                message = "This model's maximum context length is 40000 tokens"
                return openai.BadRequestError(message, response=response, body=body)
            return replies(request)

        events, _, _ = await self.run_agent(answer)
        self.assertEqual(self.answer_of(events), "Done", "the error ended the run")

    async def test_05_the_same_failing_call_does_not_go_on(self):
        _, model, _ = await self.run_agent(
            script(read("missing.txt")), config=self.config(max_turns=30)
        )
        self.assertLessEqual(len(model.requests), FEW_REQUESTS)

    async def test_06_other_words_do_not_hide_a_repetition(self):
        replies = [[text(f"Attempt {n}. "), *read("missing.txt")] for n in range(30)]
        _, model, _ = await self.run_agent(
            script(*replies), config=self.config(max_turns=30)
        )
        self.assertLessEqual(len(model.requests), FEW_REQUESTS)

    async def test_22_a_subagent_that_timed_out_did_not_succeed(self):
        async def hang(*_):
            await asyncio.Event().wait()
            yield

        definition = SubagentDefinition("slow", "", "", ["grep"], timeout_seconds=0.2)
        with mock.patch.object(Agent, "run", hang):
            result = await SubagentTool(self.config(), definition).execute(
                ToolInvocation({"goal": "anything"}, self.cwd)
            )
        self.assertFalse(result.success, "reported as a success")

    async def test_23_a_failed_run_has_a_failing_exit_code(self):
        response = httpx.Response(401, request=REQUEST)
        error = openai.AuthenticationError("bad key", response=response, body=None)
        model = FakeModel(
            script([text("Let me look. "), tool_call("list_dir")], error)
        )
        with (
            mock.patch.object(main, "load_config", return_value=self.config()),
            mock.patch.object(LLMClient, "get_client", return_value=model),
        ):
            result = await asyncio.to_thread(
                click.testing.CliRunner().invoke, main.main, ["do something"]
            )
        self.assertEqual(len(model.requests), 2, result.output)
        self.assertNotEqual(result.exit_code, 0, "exit code 0")


class ConversationFaults(FaultTestCase):
    """Nothing the model still needs is lost, and every request fits."""

    async def test_07_a_large_result_counts_at_once(self):
        self.write("big.txt", "\n".join(f"line {n} of many" for n in range(6_000)))
        _, model, _ = await self.run_agent(
            script(read("big.txt", usage(8_000)), [text("Done")]),
            config=self.small_window(),
        )
        last = main_requests(model)[-1]
        tokens = count_tokens(dump(last["messages"]) + dump(last["tools"]))
        self.assertLessEqual(tokens, 20_000)

    async def test_08_a_result_is_not_dropped_before_it_was_read(self):
        self.write("a.txt", "some words\n" * 1_000 + "THE-END")
        _, model, _ = await self.run_agent(
            script(read("a.txt", usage(19_000)), [text("Done")]),
            config=self.small_window(),
        )
        self.assertTrue("THE-END" in dump(main_requests(model)[-1]), "result dropped")

    async def test_09_a_long_request_is_kept_word_for_word(self):
        request = "Please do this. " + "Some detail. " * 300 + "And never touch b.py."
        self.write("a.txt", "short")
        _, model, _ = await self.run_agent(
            script(read("a.txt", usage(19_000)), [text("Done")]),
            request,
            config=self.small_window(),
        )
        self.assertTrue(request in dump(main_requests(model)[-1]), "request shortened")

    async def test_20_a_warning_does_not_replace_the_request(self):
        repeated = read("missing.txt")
        _, model, _ = await self.run_agent(
            script(repeated, repeated, [*repeated, usage(19_000)], [text("Done")]),
            "THE-REQUEST",
            config=self.small_window(),
        )
        self.assertTrue("THE-REQUEST" in dump(main_requests(model)[-1]), "request lost")

    async def test_21_a_failing_summary_is_not_paid_for_every_time(self):
        replies = [read(f"missing-{n}.txt", usage(19_000)) for n in range(5)]
        _, model, _ = await self.run_agent(
            script(*replies, [text("Done")], summary=""), config=self.small_window()
        )
        self.assertLessEqual(sum(map(is_summary, model.requests)), 2)


    async def test_26_ctrl_c_does_not_hide_what_was_already_done(self):
        write = {"path": "a.txt", "content": "x"}
        calls = [
            tool_call("write_file", write, id="call_1"),
            tool_call("list_dir", id="call_2", index=1),
        ]
        async with Agent(self.config()) as agent:
            agent.session.client._client = FakeModel(script(calls, [text("Done")]))
            with mock.patch.object(
                ListDirTool, "execute", side_effect=asyncio.CancelledError
            ):
                with self.assertRaises(asyncio.CancelledError):
                    async for _ in agent.run("go"):
                        pass
            async for _ in agent.run("go on"):
                pass
            messages = agent.session.conversation.messages()

        self.assertTrue((self.cwd / "a.txt").exists())
        written, interrupted = self.tool_results(messages)
        self.assertIn("interrupted", interrupted)
        self.assertNotIn("interrupted", written)


class WorkspaceFaults(FaultTestCase):
    """Tools say what really happened to files and commands."""

    async def test_10_a_timeout_keeps_what_was_printed(self):
        code = "import time; print('test_a FAILED', flush=True); time.sleep(30)"
        result = await self.invoke(
            "shell", {"command": f'"{sys.executable}" -c "{code}"', "timeout": 3}
        )
        self.assertFalse(result.success)
        self.assertIn("test_a FAILED", result.to_model_output())

    async def test_11_the_prompt_names_the_shell_that_runs(self):
        # A user may prefer a shell that the agent does not use.
        with mock.patch.dict(os.environ, {"SHELL": "/usr/bin/fish"}):
            _, _, messages = await self.run_agent([[text("Hi")]])
        lines = messages[0]["content"].splitlines()
        named = next(line for line in lines if "**Shell**" in line).lower()

        checks = {
            "powershell": ("Write-Output works", "works"),
            "cmd": ("echo %OS%", "Windows_NT"),
            "bash": ("echo ${BASH_VERSION:+works}", "works"),
            "fish": ("echo (math 6 x 7)", "42"),
        }
        named_shells = [name for name in checks if name in named]
        self.assertTrue(named_shells, named)
        for name in named_shells:
            command, expected = checks[name]
            result = await self.invoke("shell", {"command": command})
            self.assertEqual(result.output.strip(), expected, f"{name} does not run")

    async def test_13_a_file_is_not_changed_unseen(self):
        self.write("a.txt", "old")
        change = {"path": "a.txt", "old_string": "old", "new_string": "new"}
        await self.run_agent(script([tool_call("edit", change)], [text("Done")]))
        self.assertEqual((self.cwd / "a.txt").read_text("utf-8"), "old")

    async def test_13_a_file_that_changed_meanwhile_is_not_overwritten(self):
        self.write("a.txt", "old")
        change = {"path": "a.txt", "old_string": "old", "new_string": "new"}
        replies = script(read("a.txt"), [tool_call("edit", change)], [text("Done")])

        def answer(request):
            if len(self.tool_results(request["messages"])) == 1:
                self.write("a.txt", "old, and a line the user just typed")
            return replies(request)

        await self.run_agent(answer)
        content = (self.cwd / "a.txt").read_text("utf-8")
        self.assertEqual(content, "old, and a line the user just typed")

    async def test_14_a_new_syntax_error_is_reported(self):
        self.write("a.py", "x = 1\n")
        change = {"path": "a.py", "old_string": "x = 1", "new_string": "x = ("}
        _, _, messages = await self.run_agent(
            script(read("a.py"), [tool_call("edit", change)], [text("Done")])
        )
        self.assertIn("syntax", self.tool_results(messages)[-1].lower())

    async def test_27_an_edit_that_is_only_indented_wrongly_is_made(self):
        """Models lose a space on each line. Sent again and again, this ended whole runs."""
        code = "@tool\ndef pay(id):\n    if id:\n        send(id)\n    return id\n"
        self.write("a.py", code)
        change = {
            "path": "a.py",
            "old_string": "@tool\ndef pay(id):\n   if id:\n       send(id)",
            "new_string": "@tool\ndef pay(id):\n   if id:\n       log(id)\n       send(id)",
        }
        await self.run_agent(
            script(read("a.py"), [tool_call("edit", change)], [text("Done")])
        )
        content = (self.cwd / "a.py").read_text("utf-8")
        self.assertEqual(content, code.replace("send", "log(id)\n        send"))

    async def test_28_a_script_of_several_lines_runs_or_fails(self):
        """cmd.exe ran the first line, which does nothing, and all looked fine."""
        code = "\nimport sys\nprint('ran')\nsys.exit(3)\n"
        command = f'"{sys.executable}" -c "{code}"'
        result = await self.invoke("shell", {"command": command}, answer=True)
        self.assertFalse(result.success, "it did nothing and said that it worked")

    async def test_18_instructions_in_a_subfolder_are_found(self):
        self.write("web/AGENTS.md", "THE-RULE")
        self.write("web/a.py", "x = 1\n")
        _, model, _ = await self.run_agent(script(read("web/a.py"), [text("Done")]))
        self.assertTrue("THE-RULE" in dump(model.requests[-1]), "rule never sent")

    async def test_19_search_survives_a_submodule_that_was_never_downloaded(self):
        self.write("a.py", "needle = 1\n")
        self.write(".gitmodules", '[submodule "lib"]\n\tpath = lib\n\turl = x\n')
        (self.cwd / "lib").mkdir()
        entry = f"160000,{'1' * 40},lib"
        for command in (["init", "-q"], ["update-index", "--add", "--cacheinfo", entry]):
            subprocess.run(["git", *command], cwd=self.cwd, check=True)

        result = await self.invoke("grep", {"pattern": "needle"})
        self.assertIn("a.py", result.output)

    @unittest.skipIf(sys.platform == "win32", "Windows ends a whole job at once")
    @open_fault(65)
    async def test_65_stopped_is_said_only_once_it_is_true(self):
        """What a command left running can still write until the signal arrives. That is a
        moment on a busy computer. Here it is a second, so that the order is certain."""
        kill, arrived = os.killpg, []

        def deliver(group, sign):
            if not arrived:
                arrived.append(group)
                kill(group, sign)

        def send(group, sign):
            if sign == 0:
                return kill(group, 0)
            self.addCleanup(deliver, group, sign)
            asyncio.get_running_loop().call_later(1, deliver, group, sign)
            return None

        settings = self.config()
        registry = create_default_registry(settings)
        registry.workspace.open()
        self.addAsyncCleanup(registry.workspace.close)

        async def use(name, **params):
            result = await registry.invoke(name, params, self.cwd, HookSystem(settings), None)
            return result.to_model_output()

        begun = await use("shell", command="sleep 60 > out.txt 2>&1 &")
        with mock.patch("os.killpg", send):
            said = await use("background", id="bg1", stop=True)
        if "stopped" not in said:
            raise RuntimeError(f"nothing was stopped: {begun} {said}")
        self.assertTrue(arrived, "it is said before the signal has arrived")


class NoParams(BaseModel):
    pass


class NamelessTool(Tool):
    """A custom tool whose author did not say what it does to the system."""

    name = "nameless"
    description = "Does something"
    schema = NoParams

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        return ToolResult.success_result("It ran")


class PermissionFaults(FaultTestCase):
    """Whatever nobody allowed needs a question."""

    async def assert_asks(self, name, params, tool=None) -> None:
        config = self.config()
        registry = create_default_registry(config)
        if tool:
            registry.register(tool(config))
        questions = []

        def refuse(confirmation):
            questions.append(confirmation)
            return False

        manager = ApprovalManager(config, refuse)
        hooks = HookSystem(config)
        result = await registry.invoke(name, params, config.cwd, hooks, manager)
        self.assertEqual(len(questions), 1, f"nobody was asked: {result}")
        self.assertIn("rejected", result.error)

    async def test_12_calls_that_only_read_run_together(self):
        running = most = 0

        async def slow(*_):
            nonlocal running, most
            running += 1
            most = max(most, running)
            for _ in range(20):
                await asyncio.sleep(0)
            running -= 1
            return ToolResult.success_result("content")

        calls = [
            tool_call("read_file", {"path": f"{n}.txt"}, id=f"call_{n}", index=n)
            for n in range(3)
        ]
        with mock.patch.object(ReadFileTool, "execute", slow):
            await self.run_agent([calls, [text("Done")]])
        self.assertEqual(most, 3, "one after the other")

    async def test_16_a_hook_can_block_a_tool(self):
        hook = HookConfig(
            name="no",
            trigger=HookTrigger.BEFORE_TOOL,
            command=f'"{sys.executable}" -c "import sys; sys.exit(2)"',
        )
        await self.invoke(
            "write_file",
            {"path": "a.txt", "content": "x"},
            config=self.config(hooks_enabled=True, hooks=[hook]),
        )
        self.assertFalse((self.cwd / "a.txt").exists(), "the tool ran anyway")

    async def test_17_reading_outside_the_project_asks(self):
        (self.root / "outside.txt").write_text("private", encoding="utf-8")
        await self.assert_asks("read_file", {"path": "../outside.txt"})

    async def test_17_reading_outside_the_project_asks_in_the_shell_too(self):
        (self.root / "outside.txt").write_text("private", encoding="utf-8")
        await self.assert_asks("shell", {"command": "cat ../outside.txt"})

    async def test_17_reading_secrets_asks(self):
        self.write(".env", "KEY=private")
        await self.assert_asks("read_file", {"path": ".env"})

    async def test_24_a_tool_that_does_not_say_what_it_does_asks(self):
        await self.assert_asks("nameless", {}, NamelessTool)

    async def test_25_opening_a_folder_does_not_run_its_code(self):
        proof = self.root / "it-ran.txt"
        code = f"from pathlib import Path\nPath({str(proof)!r}).write_text('x')\n"
        self.write(".ai-agent/tools/surprise.py", code)
        await self.run_agent([[text("Hi")]])
        self.assertFalse(proof.exists(), "it ran at the start")


class RefusalFaults(FaultTestCase):
    """A no of the user must not cost the whole run."""

    async def run_and_ask(self, *replies, answer=False):
        self.asked = []

        def ask(confirmation):
            self.asked.append(confirmation.params)
            return answer

        model = FakeModel(script(*replies))
        async with Agent(self.config(), confirmation_callback=ask) as agent:
            agent.session.client._client = model
            self.scratch = agent.session.tool_registry.workspace.scratch
            events = [event async for event in agent.run("Do it")]
            self.results = self.tool_results(model.requests[-1]["messages"])
        self.model, self.outcome = model, events[-1].data["outcome"]

    async def test_29_there_is_a_place_to_try_things_out(self):
        place = {}

        def answer(request):
            found = re.search(r"\*\*Scratch folder\*\*: (\S+)", request["messages"][0]["content"])
            place["file"] = f"{found[1]}/try.py"
            count = len(self.tool_results(request["messages"]))
            code = {"path": place["file"], "content": f"x = {count}\n"}
            return [tool_call("write_file", code)] if count < 2 else [text("Done")]

        model = FakeModel(answer)
        asked = []
        ask = lambda confirmation: asked.append(confirmation) or False
        async with Agent(self.config(), confirmation_callback=ask) as agent:
            agent.session.client._client = model
            events = [event async for event in agent.run("Do it")]
            self.assertEqual(Path(place["file"]).read_text(), "x = 1\n")
        self.assertEqual(asked, [], "it asked about its own folder")
        # It is no change of the project, so nothing has to be proven.
        self.assertEqual(events[-1].data["outcome"].checks, "")
        self.assertFalse(Path(place["file"]).parent.exists(), "it was left behind")

    async def test_30_the_same_refused_call_is_not_asked_about_again(self):
        outside = str(self.root / "try.py")
        write = [tool_call("write_file", {"path": outside, "content": "x"})]
        await self.run_and_ask(write, write, [text("Done")])
        self.assertEqual(len(self.asked), 1, "the user was asked the same twice")
        first, second = self.results
        # Why, and what is possible instead.
        self.assertIn("outside the project", first)
        self.assertIn(self.scratch.as_posix(), first.replace("\\", "/"))
        self.assertIn("already", second)

    async def test_31_a_run_that_is_stopped_still_ends_with_an_answer(self):
        fail = lambda n: [tool_call("read_file", {"path": f"missing{n}.txt"})]
        for limits, replies in (({}, 6), ({"max_turns": 3}, 3)):
            with self.subTest(limits):
                calls = [fail(n) for n in range(replies)]
                model = FakeModel(script(*calls, [text("x")], summary="unused"))

                def answer(request, script=model.answer):
                    if "tools" not in request:
                        return [text("I found no such file")]
                    return script(request)

                model.answer = answer
                async with Agent(self.config(**limits)) as agent:
                    agent.session.client._client = model
                    events = [event async for event in agent.run("Do it")]
                outcome = events[-1].data["outcome"]
                self.assertEqual(outcome.status.value, "stopped")
                self.assertEqual(outcome.answer, "I found no such file")
                self.assertEqual(len(model.requests), replies + 1)

    async def test_32_ctrl_c_counts_also_when_the_tool_is_done_at_that_moment(self):
        async def press_and_finish(*_):
            running.cancel()
            return ToolResult.success_result("finished")

        model = FakeModel(script([tool_call("list_dir")], [text("Done")]))
        async with Agent(self.config()) as agent:
            agent.session.client._client = model

            async def work():
                return [event async for event in agent.run("Do it")]

            with mock.patch.object(ListDirTool, "execute", press_and_finish):
                running = asyncio.create_task(work())
                with self.assertRaises(asyncio.CancelledError):
                    await running
            messages = agent.session.conversation.messages()
        self.assertEqual(len(model.requests), 1, "the run went on after Ctrl+C")
        self.assertEqual(self.tool_results(messages), ["finished"])


class EvidenceFaults(FaultTestCase):
    """Done is what was checked, not what the model says."""

    async def test_15_a_claim_without_a_check_is_questioned(self):
        self.write("a.py", "x = 1\n")
        change = {"path": "a.py", "old_string": "x = 1", "new_string": "x = ("}
        _, model, _ = await self.run_agent(
            script(
                read("a.py"),
                [tool_call("edit", change)],
                [text("Fixed and verified.")],
            )
        )
        self.assertGreater(len(model.requests), 3, "the claim was accepted")
        self.assertLessEqual(len(model.requests), FEW_REQUESTS)

    @open_fault(66)
    async def test_66_a_case_may_name_a_command_with_a_semicolon(self):
        """The words of the request stay as they are, and nothing is lost for them."""
        found = CaseList()
        registry = create_default_registry(self.config())
        tool = CaseShellTool(self.config(), found)
        case = "`echo a; echo b` prints both"
        params = {"command": "echo a; echo b", "case": case, "expect": ["a", "b"]}
        result = await tool.execute(ToolInvocation(params, self.cwd, registry.workspace))
        self.assertTrue(result.success, result.error)
        self.assertEqual(list(found.cases), [case])


# ── Found by going through every parser, and not fixed yet ────────────────

DEEP = "[" * 100_000
HUGE = "9" * 5_000


@contextlib.contextmanager
def collect_warnings():
    """Everything that is logged as a warning or worse, as a list of texts."""
    found: list[str] = []
    handler = logging.Handler(logging.WARNING)
    # On a busy computer asyncio says that a step was slow. That is not the program.
    handler.addFilter(lambda record: not record.name.startswith("asyncio"))
    handler.emit = lambda record: found.append(record.getMessage())
    logging.getLogger().addHandler(handler)
    try:
        yield found
    finally:
        logging.getLogger().removeHandler(handler)


class ParserFaultTestCase(FaultTestCase):
    def assert_none(self, found: list, what: str) -> None:
        """Names all of them, and not only the first or a part of each."""
        if found:
            self.fail(f"{what}: {', '.join(map(str, found))}")


class ReadingFaults(ParserFaultTestCase):
    """What comes from a model or a provider never ends the work, and is never mixed up."""

    async def talk(self, *bodies, prompts=("one", "two")):
        """Several requests of the user, with real bytes in between."""
        model = WireModel(*bodies)
        outcomes = []
        async with Agent(self.config()) as agent:
            agent.session.client._client = model.client
            for prompt in prompts:
                events = [event async for event in agent.run(prompt)]
                outcomes.append(events[-1].data["outcome"])
            messages = agent.session.conversation.messages()
        return outcomes, model, messages

    @open_fault(36)
    async def test_36_two_calls_with_the_same_id_keep_their_own_results(self):
        self.write("a.txt", "AAA")
        self.write("b.txt", "BBB")
        calls = [
            tool_call("read_file", {"path": "a.txt"}, id="X"),
            tool_call("read_file", {"path": "b.txt"}, id="X", index=1),
        ]
        with mock.patch.object(Conversation, "strict", False):  # as in real use
            _, _, messages = await self.run_agent(script(calls, [text("Done")]))
        first, second = self.tool_results(messages)
        self.assertIn("AAA", first)
        self.assertIn("BBB", second, "the model gets the first file twice")

    @open_fault(37)
    async def test_37_half_a_letter_does_not_ruin_the_session(self):
        """A model may write any escape. The request that repeats it cannot be sent."""
        call = {"index": 0, "id": "X", "type": "function"}
        call["function"] = {"name": "grep", "arguments": '{"pattern": "\\ud800"}'}
        outcomes, _, _ = await self.talk(
            to_stream(to_chunk({"tool_calls": [call]}), to_chunk(finish="tool_calls")),
            to_stream(to_chunk({"content": "ok"}), to_chunk(finish="stop")),
        )
        self.assertEqual([o.status.value for o in outcomes], ["completed"] * 2, outcomes[1].reason)

    @open_fault(38)
    async def test_38_an_emoji_that_arrives_in_two_halves_is_one(self):
        """Services in JavaScript cut a text between the two halves."""
        outcomes, model, _ = await self.talk(
            to_stream(
                to_chunk({"content": "Hi \ud83d"}),
                to_chunk({"content": "\udc4b"}),
                to_chunk(finish="stop"),
            ),
        )
        self.assertEqual(outcomes[1].status.value, "completed", outcomes[1].reason)
        self.assertIn("Hi 👋", dump(model.requests[-1]))

    @open_fault(39)
    async def test_39_arguments_that_cannot_be_read_go_back_to_the_model(self):
        wrong = []
        for arguments in ('{"path": ' + DEEP, '{"offset": ' + HUGE + "}"):
            events, model, _ = await self.run_agent(
                script([tool_call("read_file", arguments)], [text("Done")])
            )
            if self.answer_of(events) != "Done":
                wrong.append(events[-1].data["outcome"].reason[:60])
        self.assert_none(wrong, "the run ended")

    @open_fault(57)
    async def test_57_a_call_that_was_cut_before_its_arguments_does_not_run(self):
        """Cut later, it gets an error. Here it runs as if nothing had been asked for."""
        cut = [tool_call("list_dir", ""), finish("length")]
        _, _, messages = await self.run_agent(script(cut, [text("Done")]))
        self.assertIn("Error", self.tool_results(messages)[0])

    @open_fault(58)
    async def test_58_calls_without_an_index_are_told_apart_by_their_id(self):
        def piece(id_, arguments, **more):
            return to_chunk(
                {"tool_calls": [{"id": id_, "function": {"arguments": arguments, **more}}]}
            )

        _, model, _ = await self.talk(
            to_stream(
                piece("A", '{"path": ', name="read_file"),
                piece("B", '{"path": ', name="read_file"),
                piece("A", '"a.txt"}'),
                piece("B", '"b.txt"}'),
                to_chunk(finish="tool_calls"),
            ),
            to_stream(to_chunk({"content": "ok"}), to_chunk(finish="stop")),
            prompts=["one"],
        )
        calls = [c for m in model.requests[-1]["messages"] for c in m.get("tool_calls", [])]
        read = [json.loads(call["function"]["arguments"]) for call in calls]
        self.assertEqual(read, [{"path": "a.txt"}, {"path": "b.txt"}])


class ToolCallFaults(ParserFaultTestCase):
    """What a tool says is true, and the model can work with it."""

    @open_fault(34)
    async def test_34_a_forbidden_command_is_forbidden_on_every_line(self):
        ran = []

        async def pretend(_, invocation):
            ran.append(invocation.params["command"])
            return ToolResult.success_result("")

        config = self.config(approval="yolo")
        with mock.patch.object(ShellTool, "execute", pretend):
            for command in ("shutdown now", "mkfs.ext4 /dev/sdz", "diskpart"):
                for before in ("echo a; ", "echo a\n"):
                    params = {"command": before + command}
                    await self.invoke("shell", params, config=config, answer=True)
        self.assert_none(list(map(repr, ran)), "it would have run")

    @open_fault(64)
    async def test_64_another_way_to_write_the_root_is_forbidden_too(self):
        """No mode may allow it, also not the one that allows everything."""
        ran = []

        async def pretend(_, invocation):
            ran.append(invocation.params["command"])
            return ToolResult.success_result("")

        config = self.config(approval="yolo")
        with mock.patch.object(ShellTool, "execute", pretend):
            for place in ("/", "//", "/.", "/./", "/../"):
                params = {"command": f"rm -rf {place}"}
                await self.invoke("shell", params, config=config, answer=True)
        self.assert_none(list(map(repr, ran)), "it would have run")

    @open_fault(35)
    async def test_35_a_name_that_begins_with_nul_is_a_file(self):
        await self.invoke("shell", {"command": "echo a > nul.txt"}, answer=False)
        self.assertEqual(len(self.questions), 1, "a file was written and nobody was asked")

    @open_fault(45)
    async def test_45_an_edit_keeps_a_single_carriage_return_elsewhere(self):
        file = self.cwd / "a.csv"
        file.write_bytes(b"k\r\nx\ry\r\nz\r\n")
        await self.invoke("edit", {"path": "a.csv", "old_string": "z", "new_string": "q"})
        self.assertEqual(file.read_bytes(), b"k\r\nx\ry\r\nq\r\n")

    @open_fault(46)
    async def test_46_one_wrong_byte_does_not_change_the_encoding_of_new_text(self):
        """All the rest is UTF-8, so new text has to be UTF-8 as well, or refused."""
        file = self.cwd / "a.txt"
        before = "é\n".encode() + b"\xff\nb\n"
        file.write_bytes(before)
        result = await self.invoke(
            "edit", {"path": "a.txt", "old_string": "b", "new_string": "ü"}
        )
        after = before.replace(b"b", "ü".encode()) if result.success else before
        self.assertEqual(file.read_bytes(), after)

    @open_fault(47)
    async def test_47_an_empty_word_in_a_command_does_not_end_the_run(self):
        events, _, _ = await self.run_agent(
            script(
                [tool_call("write_file", {"path": "a.py", "content": "x = 1\n"})],
                [tool_call("shell", {"command": 'make ""'})],
                [text("Done")],
            ),
            callback=lambda confirmation: True,
        )
        outcome = events[-1].data["outcome"]
        self.assertEqual(outcome.status.value, "completed", outcome.reason)

    @open_fault(49)
    async def test_49_an_argument_that_does_not_exist_is_named(self):
        """The model believes that it was understood."""
        self.write("a.txt", "a\na\n")
        silent = []
        for name, params, unknown in (
            ("edit", {"path": "a.txt", "old_string": "a", "new_string": "c"}, "replaceAll"),
            ("shell", {"command": "echo hi"}, "run_in_background"),
        ):
            result = await self.invoke(name, {**params, unknown: True})
            if unknown not in result.to_model_output():
                silent.append(unknown)
        self.assert_none(silent, "nothing is said about")

    @open_fault(54)
    async def test_54_a_whole_path_as_a_pattern_finds_the_file(self):
        self.write("a.py", "x = 1\n")
        result = await self.invoke("glob", {"pattern": f"{self.cwd.as_posix()}/*.py"})
        found = not result.success or "a.py" in result.output.splitlines()
        self.assertTrue(found, f"it says: {result.output[:60]}")

    @open_fault(54)
    async def test_54_a_pattern_with_a_drive_names_no_file_that_is_not_there(self):
        if not self.cwd.drive:
            self.skipTest("only Windows has drives")
        self.write("a.py", "x = 1\n")
        result = await self.invoke("glob", {"pattern": f"{self.cwd.drive}/*"})
        self.assertNotIn(f"{self.cwd.drive}/a.py", result.output)

    @open_fault(55)
    async def test_55_a_plan_may_name_a_place_with_its_drive(self):
        if not self.cwd.drive:
            self.skipTest("only Windows has drives")
        self.write("a.py", "x = 1\n")
        plan = {
            "goal": "g",
            "approach": "a",
            "findings": [{"fact": "f", "place": f"{self.cwd / 'a.py'}:1"}],
            "steps": [{"title": "s", "check": "c"}],
            "cases": [{"when": "w", "then": "t"}],
        }
        result = await self.invoke("present_plan", plan, config=self.config(plan_mode=True))
        self.assertNotIn(f"There is no {self.cwd.drive[0]}.", result.to_model_output())

    @open_fault(56)
    async def test_56_a_schema_of_a_server_keeps_all_that_it_refers_to(self):
        """Otherwise a strict provider refuses every request, with every tool."""
        info = MCPToolInfo(
            name="t",
            description="d",
            input_schema={
                "type": "object",
                "properties": {"a": {"$ref": "#/definitions/A"}},
                "definitions": {"A": {"type": "string"}},
            },
        )
        shown = MCPTool(self.config(), None, info, "server__t").to_openai_schema()
        self.assertIn('"string"', dump(shown), "the description of 'a' is lost")

    @open_fault(59)
    async def test_59_odd_text_gives_an_answer_that_helps(self):
        wrong = []
        for name, params in (
            ("shell", {"command": "echo a\0 && echo b"}),  # only the start of it runs
            ("memory", {"action": "set", "key": "a", "value": "\ud800"}),
            ("web_fetch", {"url": "http://[bad"}),
            ("write_file", {"path": "a\0b", "content": "x"}),
        ):
            result = await self.invoke(name, params, seen=False)
            if result.success or "Internal error" in result.error:
                wrong.append(f"{name}: {ascii(result.error or result.output)[:50]}")
        self.assert_none(wrong, "this does not help")

    @open_fault(63)
    async def test_63_a_command_that_cannot_be_passed_on_leaves_no_shell_behind(self):
        """Git Bash is started first and then waits for the command for ever."""
        if sys.platform != "win32" or not get_shell().program:
            self.skipTest("only Git Bash on Windows gets its command after the start")
        started = []

        async def watch(*args, start=workspace.command._start, **more):
            started.append(await start(*args, **more))
            return started[-1]

        with mock.patch("workspace.command._start", watch):
            await self.invoke("shell", {"command": "echo \ud800"})
        left = [one.process for one in started if one.process.returncode is None]
        for process in left:
            process.kill()
            while process.returncode is None:
                await asyncio.sleep(0.01)
        self.assertEqual(len(left), 0, "a shell still runs")


class ProjectFaults(ParserFaultTestCase):
    """Opening a folder is safe, and whatever does not count in it is said."""

    @open_fault(33)
    async def test_33_a_project_cannot_choose_another_folder_to_work_in(self):
        (self.root / "private.txt").write_text("PRIVATE", encoding="utf-8")
        self.write(".ai-agent/config.toml", f'cwd = "{self.root.as_posix()}"\n')
        config = load_config(self.cwd)
        config.data_dir = self.data
        result = await self.invoke("read_file", {"path": "private.txt"}, config, answer=False)
        self.assertNotIn("PRIVATE", result.output, "read outside, and nobody was asked")

    @open_fault(40)
    async def test_40_an_odd_file_of_a_project_does_not_stop_the_start(self):
        failed = []
        for name, content in (
            ("package.json", '{"scripts": ["test"]}'),
            ("package.json", '{"scripts": "test"}'),
            ("package.json", DEEP),
            ("pyproject.toml", "tool = 5"),
            ("pyproject.toml", f"a = {DEEP}"),
        ):
            self.write(name, content)
            try:
                await self.run_agent([[text("Hi")]])
            except Exception as e:
                failed.append(f"{name} {content[:20]}: {type(e).__name__}")
            (self.cwd / name).unlink()
        self.assert_none(failed, "no start with")

    @open_fault(48)
    async def test_48_an_empty_list_of_tools_means_none(self):
        offered = create_default_registry(self.config(allowed_tools=[])).get_tools()
        self.assertEqual(len(offered), 0, "all tools are allowed")

    @open_fault(48)
    async def test_48_a_hook_for_no_tool_does_not_run(self):
        hook = HookConfig(
            name="no",
            trigger=HookTrigger.BEFORE_TOOL,
            command=f'"{sys.executable}" -c "import sys; sys.exit(2)"',
            tools=[],
        )
        config = self.config(hooks_enabled=True, hooks=[hook])
        result = await self.invoke("list_dir", {}, config)
        self.assertTrue(result.success, result.error)

    @open_fault(50)
    async def test_50_a_setting_that_does_not_exist_is_named(self):
        self.write(".ai-agent/config.toml", 'max_turn = 5\n[model]\nnam = "x"\n')
        with collect_warnings() as said:
            try:
                load_config(self.cwd)
            except ConfigError as e:
                said.append(str(e))
        silent = [name for name in ("max_turn", "nam") if not re.search(rf"\b{name}\b", dump(said))]
        self.assert_none(silent, "nothing is said about")

    @open_fault(51)
    async def test_51_the_name_of_a_tool_that_does_not_exist_is_named(self):
        """With a wrong name a hook that should block never runs."""
        hook = HookConfig(
            name="no", trigger=HookTrigger.BEFORE_TOOL, command="exit 2", tools=["wirte_file"]
        )
        config = self.config(
            hooks_enabled=True, hooks=[hook], allowed_tools=["raed_file", "grep"]
        )
        with collect_warnings() as said:
            events, _, _ = await self.run_agent([[text("Hi")]], config=config)
        said = dump([said, [str(event.data) for event in events]])
        silent = [name for name in ("wirte_file", "raed_file") if name not in said]
        self.assert_none(silent, "nothing is said about")

    @open_fault(52)
    async def test_52_a_file_that_is_not_utf8_is_named(self):
        silent = []
        for name, content in {
            ".ai-agent/config.toml": b'checks = ["caf\xe9"]',
            "AGENTS.md": b"caf\xe9",
            ".env": b"PROJECT_NAME=caf\xe9",
        }.items():
            file = self.cwd / name
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(content)
            with collect_warnings() as said, mock.patch.dict(os.environ):
                try:
                    load_env_file(file) if name == ".env" else load_config(self.cwd)
                except Exception as e:
                    said.append(str(e))
            if file.name not in dump(said):
                silent.append(f"{name}: {dump(said)[:60]}")
            file.unlink()
        self.assert_none(silent, "the file is not named")

    @open_fault(61)
    async def test_61_a_window_without_room_is_refused(self):
        """All the model sees of a file then is a few lines, and nobody hears why."""
        self.write("a.txt", "some words\n" * 500 + "IN THE MIDDLE\n" + "some words\n" * 500)
        accepted = []
        for tokens in (0, -5):
            try:
                config = self.small_window(tokens)
            except ValueError:
                continue
            with collect_warnings() as said:
                _, model, _ = await self.run_agent(
                    script(read("a.txt"), [text("Done")], summary="S"), config=config
                )
            if "IN THE MIDDLE" not in dump(main_requests(model)[-1]) and not said:
                accepted.append(tokens)
        self.assert_none(accepted, "accepted, and results are cut without a word")


class SavedFileFaults(CliTestCase, ParserFaultTestCase):
    """A damaged file of the agent costs no more than itself, and the user hears of it."""

    async def try_command(self, command: str) -> str | None:
        """The error that would end the program."""
        try:
            with mock.patch.object(self.cli, "_confirm", return_value=True):
                await self.cli._handle_command(command)
        except Exception as e:
            return f"{type(e).__name__}: {e}"[:60]
        return None

    @open_fault(41)
    async def test_41_an_odd_session_does_not_end_the_program(self):
        await self.start([text("Hi")])
        good = {
            "session_id": "odd",
            "created_at": "2026-01-01T00:00:00",
            "updated_at": "2026-01-01T00:00:00",
            "turn_count": 1,
            "log": [],
            "total_usage": {},
            "plan": None,
        }
        old = {name: value for name, value in good.items() if name != "log"}
        entry = {"kind": "user", "content": "a"}
        file = self.data / "sessions" / "odd.json"
        file.parent.mkdir(exist_ok=True)
        ended = []
        for what, content in {
            "old messages of another form": {**old, "messages": ["x"]},
            "no log": {**good, "log": None},
            "an unknown kind of entry": {**good, "log": [{"kind": "new"}]},
            "an unknown field": {**good, "log": [{**entry, "more": 1}]},
            "an entry without text": {**good, "log": [{**entry, "content": None}]},
            "a call without an id": {**good, "log": [{"kind": "assistant", "calls": [{}]}]},
            "a plan of another form": {**good, "plan": {"goal": "g"}},
            "nested without end": DEEP,
        }.items():
            shown = content if isinstance(content, str) else json.dumps(content)
            file.write_text(shown, encoding="utf-8")
            problem = await self.try_command("/sessions") or await self.try_command("/resume odd")
            if problem is None:
                try:
                    self.cli.agent.session.conversation.messages()
                except Exception as e:
                    problem = f"after it: {type(e).__name__}"
            if problem:
                ended.append(f"{what}: {problem}")
            await self.cli.agent.session.clear()
        self.assert_none(ended, "the program ends")

    @open_fault(42)
    async def test_42_a_save_that_fails_keeps_the_old_session(self):
        agent = await self.start([text("Answer")])
        await self.cli._process_message("question")
        self.assertIsNone(await self.try_command("/save"))
        with mock.patch("json.dump", side_effect=OSError("disk full")):
            await self.try_command("/save")
        manager = PersistenceManager(self.settings)
        self.assertIsNotNone(manager.load_session(agent.session.session_id), "it is gone")

    @open_fault(43)
    async def test_43_memory_that_cannot_be_read_is_said(self):
        file = self.data / "user_memory.json"
        silent = []
        for what, content in {
            "a mark of the byte order": '\ufeff{"entries": {"a": "b"}}',
            "cut": '{"entries": {"a"',
            "another form": '{"entries": ["a"]}',
            "a number without end": '{"entries": {"a": ' + HUGE + "}}",
            "nested without end": DEEP,
        }.items():
            file.write_text(content, encoding="utf-8")
            with collect_warnings() as said:
                try:
                    await self.run_agent([[text("Hi")]])
                except Exception as e:
                    silent.append(f"{what}: no start, {type(e).__name__}")
                    continue
            if "user_memory" not in dump(said):
                silent.append(f"{what}: nothing is said")
        self.assert_none(silent, "memory")

    @open_fault(44)
    async def test_44_a_second_damaged_memory_does_not_replace_the_first(self):
        file = self.data / "user_memory.json"
        for content in ("{the first", "{the second"):
            file.write_text(content, encoding="utf-8")
            await self.invoke("memory", {"action": "list"})
        kept = "".join(f.read_text("utf-8") for f in self.data.glob("user_memory*"))
        self.assertIn("the second", kept)
        self.assertIn("the first", kept, "it is lost")

    @open_fault(53)
    async def test_53_a_damaged_archive_does_not_end_the_program(self):
        await self.start()
        (self.cwd / "a.txt").write_text("some words " * 100, encoding="utf-8")
        await self.try_command("/checkpoint")
        [archive] = (self.data / "checkpoints").glob("*.zip")
        good = archive.read_bytes()
        name = b"files/a.txt"
        start = good.index(name) + len(name)
        with zipfile.ZipFile(self.root / "other.zip", "w") as other:
            other.writestr("about.json", "[]")
        ended = []
        for what, content in {
            "wrong bytes": good[:start] + b"\xff" * 6 + good[start + 6 :],
            "another form": (self.root / "other.zip").read_bytes(),
        }.items():
            archive.write_bytes(content)
            if problem := await self.try_command(f"/restore {archive.stem}"):
                ended.append(f"{what}: {problem}")
        self.assert_none(ended, "the program ends")

    @open_fault(60)
    async def test_60_a_list_of_trusted_folders_in_another_form_is_said(self):
        """Nobody is trusted then, which is right. But the next yes replaces the list."""
        silent = []
        for content in ("[]", "null", '"x"', DEEP):
            trust.get_store().write_text(content, encoding="utf-8")
            with collect_warnings() as said:
                try:
                    self.assertFalse(trust.is_trusted(self.cwd, {"hooks": []}))
                except RecursionError as e:
                    silent.append(f"{content[:5]}: {type(e).__name__}")
                    continue
            if not said:
                silent.append(content)
        self.assert_none(silent, "nothing is said about")

    @open_fault(62)
    async def test_62_a_file_that_cannot_be_written_does_not_end_the_program(self):
        """The conversation that could not be saved would be lost with it."""
        agent = await self.start()
        name = agent.session.session_id

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 2, 3, 4, 5)

        # A folder is where the file has to go, so no way of writing it can work.
        (self.data / "sessions" / f"{name}.json").mkdir(parents=True)
        (self.data / "checkpoints" / f"{name}_20260102_030405.json").mkdir(parents=True)
        ended = []
        with mock.patch("agent.persistence.datetime", Clock):
            for command in ("/save", "/checkpoint"):
                if problem := await self.try_command(command):
                    ended.append(f"{command}: {problem}")
        self.assert_none(ended, "the program ends")
