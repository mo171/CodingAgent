import asyncio
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
from unittest import mock

import httpx
import openai
from rich.console import Console

import main
from agent.agent import Agent
from client.llm_client import LLMClient
from config.config import ApprovalPolicy, load_env_file
from config.loader import get_untrusted, load_config
from safety.trust import trust
from tests.helpers import AgentTestCase, FakeModel, text, tool_call
from ui.tui import AGENT_THEME, TUI


class CliTestCase(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.output = io.StringIO()
        console = Console(file=self.output, theme=AGENT_THEME, width=200)
        patcher = mock.patch.object(main, "console", console)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.settings = self.config()
        self.cli = main.CLI(self.settings)
        self.cli.tui = TUI(self.settings, console)

    async def start(self, *replies):
        agent = Agent(
            self.settings, self.cli._ask_for_approval, self.cli._ask_question
        )
        self.cli.agent = await agent.__aenter__()
        self.addAsyncCleanup(agent.__aexit__, None, None, None)
        self.model = FakeModel(list(replies))
        agent.session.client._client = self.model
        return agent


class DisplayTests(CliTestCase):
    async def test_unusual_tool_calls_do_not_crash_the_screen(self):
        (self.cwd / "a.txt").write_text("one\ntwo", encoding="utf-8")
        calls = [
            tool_call("no_such_tool"),
            tool_call("read_file", {"path": "a.txt", "limit": 1}),
            tool_call("read_file", {"path": "a.txt", "offset": 50}),
            tool_call("grep", {"pattern": "[/a-z]+", "case_insensitive": True}),
            tool_call("list_dir", "[1, 2]"),
        ]
        await self.start(*[[call] for call in calls], [text("Done")])

        self.assertEqual(await self.cli._process_message("go"), "Done")
        self.assertIn("[/a-z]+", self.output.getvalue())

    async def test_error_text_is_shown_as_it_is(self):
        request = httpx.Request("POST", "http://x")
        await self.start(openai.APIError("bad [/x] tag", request, body=None))

        self.assertIsNone(await self.cli._process_message("go"))
        self.assertIn("bad [/x] tag", self.output.getvalue())


class CommandTests(CliTestCase):
    async def run_command(self, command: str) -> str:
        start = len(self.output.getvalue())
        self.assertTrue(await self.cli._handle_command(command))
        return self.output.getvalue()[start:]

    async def test_approval_takes_effect(self):
        agent = await self.start()
        await self.run_command("/approval YOLO")
        manager = agent.session.approval_manager
        self.assertEqual(manager.policy, ApprovalPolicy.YOLO)
        self.assertIn("auto-edit", await self.run_command("/approval nonsense"))

    async def test_model_name_keeps_its_case(self):
        await self.start()
        await self.run_command("/model Qwen/Qwen3-Coder")
        self.assertEqual(self.settings.model_name, "Qwen/Qwen3-Coder")

    async def test_config_shows_the_temperature(self):
        await self.start()
        self.settings.temperature = 0.5
        self.assertIn("Temperature: 0.5", await self.run_command("/config"))
        self.assertEqual(self.settings.model_name, "test/model")

    async def test_save_and_resume(self):
        agent = await self.start(
            [tool_call("list_dir")], [text("Answer")], [text("Again")]
        )
        await self.cli._process_message("question")
        before = agent.session.conversation.messages()
        session_id = agent.session.session_id

        await self.run_command("/save")
        await self.run_command("/clear")
        output = await self.run_command(f"/resume {session_id}")

        self.assertIn("Resumed session", output)
        self.assertEqual(agent.session.conversation.messages()[1:], before[1:])
        self.assertEqual(
            agent.session.approval_manager.confirmation_callback,
            self.cli._ask_for_approval,
        )

    async def test_checkpoint_list_and_restore(self):
        agent = await self.start([text("Answer")])
        await self.cli._process_message("question")

        created = await self.run_command("/checkpoint before: the/refactor")
        checkpoint_id = created.split()[-1]
        self.assertTrue(checkpoint_id.endswith("_before-the-refactor"))
        self.assertIn(checkpoint_id, await self.run_command("/checkpoints"))

        await self.run_command("/clear")
        output = await self.run_command(f"/restore {checkpoint_id}")
        self.assertIn(checkpoint_id, output)
        self.assertEqual(agent.session.conversation.message_count, 2)

    async def test_sessions_from_before_the_log_can_be_resumed(self):
        agent = await self.start([text("Answer")])
        await self.cli._process_message("question")
        await self.run_command("/save")
        file = self.data / "sessions" / f"{agent.session.session_id}.json"
        saved = json.loads(file.read_text("utf-8"))
        del saved["log"]
        call = {"id": "1", "type": "function", "function": {"name": "x", "arguments": "{}"}}
        saved["messages"] = [
            {"role": "system", "content": "old"},
            {"role": "user", "content": "question"},
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "1", "content": "result"},
            {"role": "assistant", "content": "Answer"},
        ]
        file.write_text(json.dumps(saved), encoding="utf-8")

        await self.run_command(f"/resume {agent.session.session_id}")
        messages = agent.session.conversation.messages()
        self.assertNotEqual(messages[0]["content"], "old")
        self.assertEqual(messages[1:], saved["messages"][1:])

    async def test_damaged_session_files_are_skipped(self):
        await self.start()
        await self.run_command("/save")
        (self.data / "sessions" / "bad.json").write_text("{", encoding="utf-8")

        with self.assertLogs("agent.persistence", "WARNING"):
            output = await self.run_command("/sessions")
        self.assertIn(self.cli.agent.session.session_id, output)

        with self.assertLogs("agent.persistence", "WARNING"):
            self.assertIn("does not exist", await self.run_command("/resume bad"))


class InterruptTests(CliTestCase):
    async def test_ctrl_c_stops_the_request_and_not_the_program(self):
        stopped = asyncio.Event()

        class SlowModel(FakeModel):
            async def _stream(self, chunks):
                yield text("Thinking")
                try:
                    if len(self.requests) < 3:
                        await asyncio.sleep(30)
                finally:
                    stopped.set()

        model = SlowModel([[], [], []])
        prompts = iter(["first", "second", "third"])

        def read_input(*args, **kwargs):
            prompt = next(prompts, None)
            if prompt is None:
                raise EOFError
            if prompt != "third":
                press = lambda: signal.raise_signal(signal.SIGINT)
                threading.Timer(0.5, press).start()
            return prompt

        handler = signal.getsignal(signal.SIGINT)
        with (
            mock.patch.object(main.console, "input", read_input),
            mock.patch.object(LLMClient, "get_client", lambda client: model),
        ):
            await asyncio.wait_for(self.cli.run_interactive(), 15)

        self.assertTrue(stopped.is_set())
        self.assertEqual(len(model.requests), 3)
        self.assertEqual(self.output.getvalue().count("Interrupted"), 2)
        self.assertIs(signal.getsignal(signal.SIGINT), handler)

    async def test_ctrl_c_at_the_approval_question_means_no(self):
        with mock.patch("ui.tui.Prompt.ask", side_effect=KeyboardInterrupt):
            from tools.base import ToolConfirmation

            confirmation = ToolConfirmation("shell", {}, "Execute")
            self.assertFalse(self.cli._ask_for_approval(confirmation))
        self.assertFalse(self.cli._waiting_for_user)


class ConfigTests(AgentTestCase):
    def write_config(self, content: str) -> None:
        folder = self.cwd / ".ai-agent"
        folder.mkdir(exist_ok=True)
        (folder / "config.toml").write_text(content, encoding="utf-8")

    def test_project_settings_and_instructions(self):
        self.write_config('approval = "auto-edit"\n[model]\nname = "from-toml"\n')
        (self.cwd / "AGENTS.md").write_text("Use tabs", encoding="utf-8")
        trust(self.cwd, get_untrusted(self.cwd))

        config = load_config(self.cwd)

        self.assertEqual(config.approval, ApprovalPolicy.AUTO_EDIT)
        self.assertEqual(config.model_name, "from-toml")
        self.assertEqual(config.developer_instructions, "Use tabs")

    def test_model_settings_come_from_config_toml(self):
        self.write_config(
            '[model]\nname = "from-toml"\n'
            'base_url = "http://toml/v1"\napi_key = "toml-key"\n'
        )
        with mock.patch.dict(os.environ, {"BASE_URL": "http://shell/v1"}):
            config = load_config(self.cwd)
            client = LLMClient(config).get_client()

        self.assertEqual(config.model_name, "from-toml")
        self.assertEqual(client.api_key, "toml-key")
        self.assertEqual(str(client.base_url), "http://toml/v1/")

    def test_shell_variables_fill_in_what_config_toml_leaves_out(self):
        self.write_config('[model]\napi_key = ""\n')
        with mock.patch.dict(os.environ, {"BASE_URL": "http://shell/v1"}):
            config = load_config(self.cwd)
            self.assertEqual(config.base_url, "http://shell/v1")
        self.assertEqual(config.api_key, "test-key")
        self.assertEqual(config.model_name, "test/model")

    def test_project_config_keeps_the_key_of_the_user_wide_config(self):
        user_wide = self.data / "config.toml"
        user_wide.write_text(
            '[model]\nname = "everywhere"\napi_key = "user-key"\n', encoding="utf-8"
        )
        self.write_config('[model]\nname = "here"\n')

        with mock.patch("config.loader.get_system_config_path", return_value=user_wide):
            config = load_config(self.cwd)

        self.assertEqual(config.model_name, "here")
        self.assertEqual(config.api_key, "user-key")

    def test_env_file_cannot_set_the_model(self):
        env_file = self.cwd / ".env"
        env_file.write_text(
            "API_KEY=a\nBASE_URL=b\nMODEL=c\nPROJECT_NAME=Mine\n"
            "PROJECT_OBJECTIVE=From the file\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"PROJECT_NAME": "Shell"}, clear=True):
            load_env_file(env_file)
            self.assertEqual(
                dict(os.environ),
                {"PROJECT_NAME": "Shell", "PROJECT_OBJECTIVE": "From the file"},
            )

    def test_missing_key_says_where_to_put_it(self):
        with mock.patch.dict(os.environ):
            del os.environ["API_KEY"]
            errors = self.config().validate()
        self.assertEqual(len(errors), 1)
        self.assertIn("api_key", errors[0])
        self.assertIn(str(self.cwd / ".ai-agent" / "config.toml"), errors[0])

    def test_key_is_not_shown_when_the_config_is_printed(self):
        config = self.config(model={"api_key": "toml-key"})
        self.assertNotIn("toml-key", f"{config!r} {config} {config.to_dict()}")
        self.assertEqual(config.model_copy(deep=True).api_key, "toml-key")

    def test_relative_folder_becomes_absolute(self):
        if Path.cwd().drive != self.cwd.drive:
            self.skipTest("different drives")
        config = load_config(Path(os.path.relpath(self.cwd)))
        self.assertEqual(config.cwd, self.cwd)

    def test_invalid_toml_names_the_file(self):
        self.write_config("a = [")
        with self.assertLogs("config.loader", "WARNING") as logs:
            load_config(self.cwd)
        self.assertIn(str(self.cwd), logs.output[0])
        self.assertNotIn("{path}", logs.output[0])


class ProgramTests(AgentTestCase):
    """Start the real program in its own process."""

    def run_program(self, *arguments):
        return subprocess.run(
            [sys.executable, "main.py", "--cwd", str(self.cwd), *arguments],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "PYTHONIOENCODING": "cp1252", "API_KEY": "x"},
            timeout=60,
        )

    def test_bad_configuration_is_one_clear_message(self):
        folder = self.cwd / ".ai-agent"
        folder.mkdir()
        (folder / "config.toml").write_text('max_turns = "many"', encoding="utf-8")

        result = self.run_program("hello")

        self.assertEqual(result.returncode, 1)
        self.assertIn(b"Configuration Error", result.stdout)
        self.assertNotIn(b"Traceback", result.stderr)

    def test_importing_main_does_not_start_it(self):
        self.assertTrue(callable(main.main))
