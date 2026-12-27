"""Every fault the harness once had, as a test that says how it must behave.

A fault that is known but not fixed yet is marked with @open_fault from tests/helpers.py,
and the number is the step that ends it. `python -m unittest tests.test_faults -v` lists them. With SHOW_OPEN_FAULTS=1 in
the environment they fail and show why.

A new fault is added here first. These tests use only what the agent does as seen from
outside (requests, results, files), so a new design inside does not change them.
"""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from unittest import mock

import click.testing
import httpx
import openai
from pydantic import BaseModel

from agent.agent import Agent
from agent.events import AgentEventType
from client.llm_client import LLMClient
from config.config import HookConfig, HookTrigger, ModelConfig
from hooks.hook_system import HookSystem
import main
from safety.approval import ApprovalManager
from tests.helpers import (
    AgentTestCase,
    FakeModel,
    finish,
    full_response,
    text,
    tool_call,
    usage,
)
from tools.base import Tool, ToolInvocation, ToolResult
from tools.builtin.list_dir import ListDirTool
from tools.builtin.read_file import ReadFileTool
from tools.registry import create_default_registry
from tools.subagents import SubagentDefinition, SubagentTool
from utils.text import count_tokens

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
