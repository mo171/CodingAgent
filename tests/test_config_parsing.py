"""The settings: what is read, what is refused, and that a damaged file is named.

The first settings are tested in tests/test_cli.py, what a project may set in
tests/test_trust.py.
"""

from dataclasses import dataclass, field
from enum import Enum
import json
import os
from unittest import mock

from config.config import load_env_file
from config.loader import get_data_dir, get_untrusted, load_config
from safety.trust import trust
from tests.helpers import AgentTestCase, load_cases, text
from utils.errors import ConfigError
from workspace.checks import find_checks


@dataclass
class ConfigCase:
    why: str
    toml: str
    values: dict = field(default_factory=dict)
    error: list[str] = field(default_factory=list)


class ConfigTestCase(AgentTestCase):
    def setUp(self):
        super().setUp()
        # The one for all projects. It needs no trust.
        self.everywhere = self.root / "config.toml"
        self.here = self.cwd / ".ai-agent" / "config.toml"
        self.here.parent.mkdir()
        patcher = mock.patch("config.loader.get_system_config_path", return_value=self.everywhere)
        patcher.start()
        self.addCleanup(patcher.stop)

    def look_up(self, value, place: str):
        for name in place.split("."):
            if isinstance(value, list):
                value = value[int(name)]
            else:
                value = value[name] if isinstance(value, dict) else getattr(value, name)
        return value.value if isinstance(value, Enum) else value


class SettingsTests(ConfigTestCase):
    def test_every_form(self):
        for case in load_cases("config", ConfigCase):
            self.everywhere.write_bytes(case.toml.encode("utf-8"))
            with self.subTest(case.why):
                self.assertTrue(bool(case.values) != bool(case.error), "say one of them")
                if case.error:
                    with self.assertRaises(ConfigError) as caught:
                        load_config(self.cwd)
                    for part in case.error:
                        self.assertIn(part, str(caught.exception))
                    continue
                with self.assertNoLogs("config.loader", "WARNING"):
                    config = load_config(self.cwd)
                for place, value in case.values.items():
                    self.assertEqual(self.look_up(config, place), value, place)

    def test_the_project_changes_only_what_it_names(self):
        self.everywhere.write_text('max_turns = 5\n[model]\nname = "a"\ntemperature = 0.5\n')
        self.here.write_text('[model]\nname = "b"\n')
        config = load_config(self.cwd)
        self.assertEqual(
            (config.max_turns, config.model.name, config.model.temperature), (5, "b", 0.5)
        )

    def test_a_project_can_switch_off_a_server_and_the_rest_of_it_stays(self):
        self.everywhere.write_text('[mcp_servers.a]\ncommand = "x"\nenv = {A = "1", B = "2"}\n')
        self.here.write_text('[mcp_servers.a]\nenabled = false\nenv = {B = "3"}\n')
        trust(self.cwd, get_untrusted(self.cwd))
        server = load_config(self.cwd).mcp_servers["a"]
        self.assertEqual(
            (server.enabled, server.command, server.env), (False, "x", {"A": "1", "B": "3"})
        )

    def test_a_list_of_the_project_replaces_the_other(self):
        self.everywhere.write_text('allowed_tools = ["grep", "glob"]\n')
        self.here.write_text('allowed_tools = ["read_file"]\n')
        self.assertEqual(load_config(self.cwd).allowed_tools, ["read_file"])

    def test_settings_survive_a_round_trip(self):
        self.everywhere.write_text(
            'max_turns = 5\ndata_dir = "d"\n[model]\nname = "a"\napi_key = "secret"\n'
            '[[hooks]]\nname = "h"\ntrigger = "on_error"\ncommand = "x"\n'
            '[mcp_servers.a]\ncommand = "x"\n'
        )
        config = load_config(self.cwd)
        shown = json.loads(json.dumps(config.to_dict()))
        self.assertNotIn("secret", json.dumps(shown))
        self.assertEqual(type(config)(**shown).to_dict(), config.to_dict())

    def test_where_the_data_is(self):
        for given, expected in {
            "data": self.cwd / "data", "../data": self.root / "data",
            self.root.as_posix(): self.root,
        }.items():
            with self.subTest(given):
                self.everywhere.write_text(f'data_dir = "{given}"\n', encoding="utf-8")
                self.assertEqual(get_data_dir(load_config(self.cwd)), expected)

    async def test_no_turns_at_all_is_said(self):
        for turns in (0, -1):
            events, _, _ = await self.run_agent([[text("Hi")]], config=self.config(max_turns=turns))
            outcome = events[-1].data["outcome"]
            self.assertEqual(outcome.status.value, "stopped")
            self.assertIn(f"Maximum turns ({turns})", outcome.reason)


class DamagedSettingsTests(ConfigTestCase):
    """None of it counts then, and the user hears which file it is. A file that is not
    UTF-8 is a fault, see tests/test_faults.py."""

    GOOD = b'max_turns = 5\nchecks = ["a"]\n'

    def test_damaged_files_are_named(self):
        damaged = {
            "cut in a list": self.GOOD[:-2],
            "cut in a text": self.GOOD[:-3],
            "a name twice": self.GOOD + b"max_turns = 6\n",
            "json": b'{"max_turns": 5}',
            "a byte 0": self.GOOD + b"\0",
            # Acceptable: some editors of Windows write a mark at the start, and all the
            # settings are left out for it. It is said, with the file and the place.
            "a mark of the byte order": b"\xef\xbb\xbf" + self.GOOD,
        }
        for file, other in ((self.everywhere, self.here), (self.here, self.everywhere)):
            for name, content in damaged.items():
                with self.subTest(name, file=file.parent.name):
                    file.write_bytes(content)
                    other.write_text("max_turns = 9\n")
                    with self.assertLogs("config.loader", "WARNING") as logs:
                        config = load_config(self.cwd)
                    self.assertEqual((config.max_turns, config.checks), (9, None))
                    self.assertEqual(len(logs.output), 1)
                    self.assertIn(str(file), logs.output[0])
                    self.assertRegex(logs.output[0], r"line \d|end of document")
            file.unlink()

    def test_an_empty_file_is_no_damage(self):
        for content in (b"", b"\n", b"# nothing yet\r\n"):
            with self.subTest(content):
                self.here.write_bytes(content)
                with self.assertNoLogs("config.loader", "WARNING"):
                    self.assertEqual(load_config(self.cwd).max_turns, 100)

    def test_a_folder_instead_of_a_file(self):
        self.here.mkdir()
        self.assertEqual(load_config(self.cwd).max_turns, 100)


class EnvironmentFileTests(ConfigTestCase):
    def test_the_forms_of_a_line(self):
        file = self.cwd / ".env"
        file.write_text(
            "\ufeff# a comment\nPROJECT_NAME = 'A # b'\nexport PROJECT_OBJECTIVE=\"x\\ny\"\n"
            "EMPTY=\nALONE\nno line at all !\nREST=1 # said\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            load_env_file(file)
            found = dict(os.environ)
        self.assertEqual(
            found,
            {"PROJECT_NAME": "A # b", "PROJECT_OBJECTIVE": "x\ny", "EMPTY": "", "REST": "1"},
        )

    def test_a_file_that_is_missing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            load_env_file(self.cwd / "nowhere")
            self.assertEqual(dict(os.environ), {})


class ProjectFileTests(ConfigTestCase):
    """The checks of a project are guessed from its files. Files that are damaged in other
    ways are a fault, see tests/test_faults.py."""

    def test_files_that_say_nothing(self):
        for name, content in (
            ("package.json", ""), ("package.json", "{"), ("package.json", "[1]"),
            ("package.json", "null"), ("package.json", '{"scripts": null}'),
            ("package.json", '{"scripts": {"test": ["x"]}}'),
            ("package.json", '{"scripts": {"test": "echo no test specified"}}'),
            ("package.json", '\ufeff{"scripts": {"test": "x"}}'),
            ("pyproject.toml", ""), ("pyproject.toml", "[tool"), ("pyproject.toml", "tool = []"),
            ("Makefile", "TEST := 1\n"),
        ):
            with self.subTest(name, content=content):
                (self.cwd / name).write_text(content, encoding="utf-8")
                self.assertEqual(find_checks(self.cwd), [])
                (self.cwd / name).unlink()


if __name__ == "__main__":
    import unittest

    unittest.main()
