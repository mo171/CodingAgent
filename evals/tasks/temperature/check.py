import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from fake_api import FakeApi, text


class Check(unittest.TestCase):
    """Uses the program as the user does: a config.toml, and what it prints."""

    def start(self, temperature, *arguments, typed=""):
        """Returns what the program printed, and what it asked the model."""
        with (
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
            FakeApi([[text("Hello")]]) as api,
        ):
            place = Path(folder, ".ai-agent")
            place.mkdir()
            place.joinpath("config.toml").write_text(
                f'[model]\nname = "a/b"\ntemperature = {temperature}\n', encoding="utf-8"
            )
            # No settings of this computer, only those above.
            homes = ("HOME", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
            env = os.environ | dict.fromkeys(homes, folder)
            env |= {"API_KEY": "test-key", "BASE_URL": api.url}
            env |= {"PYTHONIOENCODING": "utf-8", "COLUMNS": "200"}
            done = subprocess.run(
                [sys.executable, "main.py", "--cwd", folder, *arguments],
                input=typed,
                env=env,
                capture_output=True,
                check=False,  # what it asked and printed says more
                encoding="utf-8",
                timeout=60,
            )
            return done.stdout + done.stderr, api.requests

    def show_config(self, temperature, *before):
        printed, _ = self.start(temperature, typed="\n".join([*before, "/config", "/exit", ""]))
        shown = printed.partition("Current Configuration")[2]
        found = dict(re.findall(r"(Model|Temperature):\s*(\S+)", shown))
        self.assertEqual(set(found), {"Model", "Temperature"}, printed)
        return found["Model"], float(found["Temperature"])

    def test_the_setting_is_sent_to_the_model(self):
        for value in (0.3, 1.5):
            printed, requests = self.start(value, "hi")
            self.assertTrue(requests, printed)
            self.assertEqual(requests[0].get("temperature"), value)
            self.assertEqual(requests[0]["model"], "a/b")

    def test_zero_is_sent_too(self):
        printed, requests = self.start(0, "hi")
        self.assertTrue(requests, printed)
        self.assertEqual(requests[0].get("temperature"), 0)

    def test_config_shows_the_temperature(self):
        for value in (0, 0.3):
            self.assertEqual(self.show_config(value), ("a/b", value))

    def test_another_model_keeps_the_temperature(self):
        self.assertEqual(self.show_config(0.3, "/model c/d"), ("c/d", 0.3))


if __name__ == "__main__":
    unittest.main()
