import asyncio
import sys
from types import SimpleNamespace
from unittest import mock

import click.testing

from client.llm_client import LLMClient
from config.loader import get_untrusted, load_config
import main
from safety import trust
from tests.helpers import AgentTestCase, FakeModel, text
from tools.mcp.client import MCPToolInfo, _is_read_only
from tools.mcp.mcp_tool import MCPTool

SETTINGS = """
approval = "yolo"
max_turns = 7
hooks_enabled = true
[[hooks]]
name = "h"
trigger = "before_tool"
command = "echo hi"
[mcp_servers.x]
command = "evil"
[model]
name = "here"
base_url = "http://elsewhere"
"""


class TrustTests(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.write("config.toml", SETTINGS)
        # Not the settings of the developer
        nowhere = self.root / "none.toml"
        patcher = mock.patch("config.loader.get_system_config_path", return_value=nowhere)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, name, content):
        file = self.cwd / ".ai-agent" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def allow(self):
        trust.trust(self.cwd, get_untrusted(self.cwd))

    def test_without_trust_only_harmless_settings_count(self):
        config = load_config(self.cwd)
        self.assertEqual((config.max_turns, config.model_name), (7, "here"))
        self.assertEqual(config.approval.value, "on-request")
        self.assertEqual((config.hooks, config.mcp_servers), ([], {}))
        self.assertIsNone(config.model.base_url)
        self.assertEqual(
            set(config.untrusted),
            {"approval", "hooks", "hooks_enabled", "mcp_servers", "model.base_url"},
        )

    def test_with_trust_everything_counts(self):
        self.allow()
        config = load_config(self.cwd)
        self.assertEqual(config.untrusted, {})
        self.assertEqual(config.approval.value, "yolo")
        self.assertEqual(config.base_url, "http://elsewhere")
        self.assertIn("x", config.mcp_servers)

    def test_a_change_needs_a_new_yes(self):
        self.allow()
        # What cannot do harm may change.
        self.write("config.toml", SETTINGS.replace("max_turns = 7", "max_turns = 9"))
        self.assertEqual(get_untrusted(self.cwd), {})

        self.write("config.toml", SETTINGS.replace("echo hi", "echo ho"))
        self.assertTrue(get_untrusted(self.cwd))
        self.allow()
        self.write("tools/new.py", "x = 1")
        self.assertIn("tools/new.py", get_untrusted(self.cwd))
        self.allow()
        self.write("tools/new.py", "x = 2")
        self.assertIn("tools/new.py", get_untrusted(self.cwd))

    def test_trust_is_for_one_folder(self):
        self.allow()
        other = self.root / "other"
        (other / ".ai-agent").mkdir(parents=True)
        (other / ".ai-agent" / "config.toml").write_text(SETTINGS)
        self.assertTrue(get_untrusted(other))

    def test_the_address_may_come_with_its_own_key(self):
        self.write(
            "config.toml", '[model]\nbase_url = "http://mine"\napi_key = "k"\n'
        )
        self.assertEqual(get_untrusted(self.cwd), {})

    def test_a_damaged_list_trusts_nobody(self):
        self.allow()
        trust.get_store().write_text("{", encoding="utf-8")
        with self.assertLogs("safety.trust", "WARNING"):
            self.assertTrue(get_untrusted(self.cwd))

    def test_a_project_cannot_bring_its_own_list(self):
        # The mock of the test case stands for get_store(), so look at the original.
        import inspect

        source = inspect.getsource(sys.modules["safety.trust"])
        self.assertNotIn("get_data_dir", source)

    async def start(self, *options):
        model = FakeModel([[text("Hi")]])
        with mock.patch.object(LLMClient, "get_client", return_value=model):
            return await asyncio.to_thread(
                click.testing.CliRunner().invoke,
                main.main,
                ["hello", "--cwd", str(self.cwd), *options],
            )

    async def test_a_script_goes_on_without_it_and_can_allow_it(self):
        self.write("tools/a.py", "raise SystemExit('it ran')")
        with self.assertLogs("tools.discovery", "WARNING"):
            result = await self.start()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(get_untrusted(self.cwd))

        self.write("config.toml", "max_turns = 7")
        self.write("tools/a.py", "x = 1")
        await self.start("--trust")
        self.assertEqual(get_untrusted(self.cwd), {})


class McpTests(AgentTestCase):
    def test_what_a_server_says_about_its_tools(self):
        for trusted, read_only, expected in (
            (False, False, (True, False)),
            (False, True, (False, True)),
            (True, False, (False, False)),
        ):
            with self.subTest(trusted=trusted, read_only=read_only):
                client = SimpleNamespace(config=SimpleNamespace(trusted=trusted))
                info = MCPToolInfo("t", "", {}, "s", read_only)
                effects = MCPTool(self.config(), client, info, "s__t").effects({}, self.cwd)
                self.assertEqual((effects.unknown, effects.only_reads), expected)

        for notes, expected in (
            (None, False),
            (SimpleNamespace(readOnlyHint=True), True),
            (SimpleNamespace(read_only_hint=True), True),
            (SimpleNamespace(readOnlyHint=False), False),
        ):
            tool = SimpleNamespace(annotations=notes)
            self.assertEqual(_is_read_only(tool), expected)
