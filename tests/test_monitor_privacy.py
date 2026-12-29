"""What must never leave this computer. The secrets here are invented."""

import hashlib
import json
from pathlib import Path
import time
import unittest

from evals import suite
from evals.monitor.privacy import (
    ALLOWED,
    MAX_FIELD,
    MAX_TEXT,
    Gate,
    Masker,
    Refused,
    _Notes,
    find_secrets,
)
from evals.monitor.spans import About, Span
from tests.test_monitor import GOAL, MonitorTest, TrialWriter, write_whole_trial

ABOUT = About("a" * 32, "task", "run", "evals", "b" * 16)
NOW = 1_798_452_000 * 10**9
# Put together here, so that no scanner takes this file for a leak.
A = "Ab1" * 8
SECRETS = {
    "NVIDIA": "nvapi-" + A,
    "OpenAI": "sk-" + A,
    "Langfuse secret": "sk-lf-" + A,
    "Langfuse public": "pk-lf-" + A,
    "GitHub": "ghp_" + A,
    "GitHub fine": "github_pat_" + A,
    "AWS": "AKIA" + "ABCDEFGH12345678",
    "web token": "eyJ" + A + "." + A + "." + A,
    "Google": "AIza" + A,
    "Hugging Face": "hf_" + A,
    "Slack": "xoxb-" + A,
    "Slack user": "xoxp-" + A,
    "Groq": "gsk_" + A,
    "Stripe": "sk_live_" + A,
    "Stripe restricted": "rk_live_" + A,
    "npm": "npm_" + A,
    "GitLab": "glpat-" + A,
}


class MaskTests(unittest.TestCase):
    def setUp(self):
        self.masker = Masker(["literal-value-of-a-key"], Path("C:/Users/Somebody"), "Somebody")
        self.gate = Gate(self.masker)

    def send(self, value) -> str:
        """The value as input of a step, exactly as it would be sent."""
        span = Span("c" * 16, None, "step", "span", NOW, NOW, input=value)
        return json.dumps(self.gate.spans("codingagent", False, ABOUT, [span]).entries)

    def test_known_forms_of_secrets_anywhere(self):
        for name, secret in SECRETS.items():
            for text in (secret, f"x={secret};", f"it is '{secret}'.", f'{{"a": "{secret}"}}'):
                for value in (text, [text], {"a": {"b": text}}, {text: 1}):
                    with self.subTest(name, value=value):
                        self.assertNotIn(A, self.send(value))
                        self.assertNotIn(secret, self.send(value))

    def test_private_keys(self):
        block = f"-----BEGIN RSA PRIVATE KEY-----\n{A}\n{A}\n-----END RSA PRIVATE KEY-----"
        for text in (block, block[:-40], json.dumps({"file": block})):
            self.assertNotIn(A, self.send(f"before {text}"))

    def test_headers_and_addresses(self):
        for text in (
            "Authorization: Bearer hunter2hunter2",
            "authorization: bearer hunter2hunter2",
            "Authorization: Basic aHVudGVyMmh1bnRlcjI=",
            '{"Authorization": "Bearer hunter2hunter2"}',
            "curl https://me:hunter2hunter2@example.com/x",
            "Authorization: Token hunter2hunter2",
            "Proxy-Authorization: Digest user=x, response=hunter2hunter2",
            'curl -H "Authorization: ApiKey id hunter2hunter2" https://example.com',
            "curl -u me:hunter2hunter2 https://example.com",
            "curl -s -X POST --user 'me:hunter2hunter2 x' https://example.com",
            "curl -sSu me:hunter2hunter2 https://example.com",
            json.dumps('curl -u "me:hunter2hunter2" https://example.com'),
            "Cookie: theme=dark; session=hunter2hunter2",
            "Set-Cookie: sid=hunter2hunter2; Path=/; HttpOnly",
            'curl -H "Cookie: a=b; sid=hunter2hunter2" https://example.com',
            '{"Cookie": "a=b; sid=hunter2hunter2"}',
            "tool --password hunter2hunter2 --verbose",
        ):
            with self.subTest(text):
                sent = self.send(text)
                self.assertNotIn("hunter2hunter2", sent)
                self.assertNotIn("aHVudGVy", sent)

    def test_values_that_belong_to_a_telling_name(self):
        for text in (
            "API_KEY=hunter2",
            "export MY_TOKEN = hunter2",
            "password: hunter2",
            'db_password = "hunter2"',
            "client_secret='hunter2'",
            '{"apiKey": "hunter2"}',
            json.dumps(json.dumps({"apiKey": "hunter2"})),
            'api_key: str = "hunter2"',
            'config["api_key"] = "hunter2"',
            '"password": "hunter2 with words"',
            "PASSWORD=hunter2(x",
            "passphrase=hunter2",
            "pass=hunter2",
            "smtp_pass: hunter2",
            "pass: hunter2",
            "SMTP_PASS: hunter2",
            "PGPASS=hunter2",
            "API_KEY=hunter2.hunter2",
            "password: hunter2.hunter2",
            '"password": "hunter2',  # the end was cut off
            "password: >\n  hunter2\n  hunter2\nname: x",
            "  - password: |-\n      hunter2\n\n      hunter2\n",
            "password: >\r\n  hunter2\r\n",
            "db_password:\n    hunter2\n",
            json.dumps("a: 1\npassword: >\n  hunter2\n  hunter2\n"),
        ):
            with self.subTest(text):
                self.assertNotIn("hunter2", self.send(text))

    def test_values_below_a_telling_name(self):
        for value in (
            {"api_key": "hunter2"},
            {"Password": ["hunter2"]},
            {"a": [{"access_token": "hunter2"}]},
            {"password": 7331733},
            {"Authorization": "Token hunter2"},
            {"headers": {"Cookie": "a=hunter2"}},
            {"passphrase": "hunter2"},
        ):
            with self.subTest(value):
                self.assertNotRegex(self.send(value), "hunter2|7331733")

    def test_the_configured_keys_themselves(self):
        self.assertNotIn("literal-value", self.send("so literal-value-of-a-key it is"))

    def test_the_home_folder_and_the_name_of_the_user(self):
        for text in (
            r"C:\Users\Somebody\code",
            r"C:\\Users\\Somebody\\code",
            "c:/users/somebody/code",
            "/c/Users/Somebody/code",
            "/mnt/c/Users/Somebody/code",
            "/home/somebody/code",
            "/Users/somebody/code",
            r"D:\Users\other-person\code",
            "made by Somebody today",
        ):
            with self.subTest(text):
                self.assertNotRegex(self.send(text).lower(), "somebody|other-person")

    def test_addresses_of_people(self):
        for text in ("Jane <jane.doe+x@mail.example.com>", "Author: jane.doe@example.org"):
            sent = self.send(text)
            self.assertNotIn("jane.doe", sent)
            self.assertIn("[email]", sent)

    def test_what_follows_a_masked_text_stays(self):
        for text, expected in (
            ("password: >\n  hunter2\nname: x", "name: x"),
            ('curl -H "Cookie: a=b" https://example.com/x', "https://example.com/x"),
            ("curl -u me:hunter2 https://example.com/x", "https://example.com/x"),
            ("Authorization: Token abc\nAccept: text", "Accept: text"),
        ):
            with self.subTest(text):
                self.assertIn(expected, self.masker.text(text))

    def test_normal_text_stays(self):
        for text in (
            "prompt_tokens=usage.prompt_tokens, total_tokens=total",
            '{"prompt_tokens": usage.prompt_tokens}',
            "api_key = self.config.api_key",
            "key=make_key(name)",
            "if token:\n        return token",
            "def f():\n    pass\n\nx = 1",
            "3 passed, bypass=no",
            "Test 1 PASS: line ends are kept\nPass: 12",
            "pip install name@1.2.3 && git clone git@github.com:a/b.git",
            "docker run -u 1000:1000 image",
            "import hf_hub_download, npm_config_registry",
            "keys:\n  - name: a\n  - name: b",
            "Basic understanding of the task-something",
            '{"completion_tokens": 10, "max_tokens": 500}',
            "def f(token: str) -> None:",
            "token = read_token(file)",
            "https://example.com/home/page",
            "risk-free",
        ):
            with self.subTest(text):
                self.assertEqual(self.masker.text(text), text)
        self.assertEqual(self.masker.field({"total_tokens": 5}, _Notes()), {"total_tokens": 5})

    def test_every_part_of_a_step_is_masked(self):
        secret = SECRETS["NVIDIA"]
        about = About(
            "a" * 32, secret, secret, "evals", "b" * 16, secret, secret, [secret], {"a": secret}
        )
        span = Span(
            "c" * 16, None, secret, "tool", NOW, NOW, secret, secret, status=secret,
            metadata={"a": [secret], secret: 1}, source=secret, model=secret, parameters={"a": secret},
            tags=[secret],
        )  # fmt: skip
        sent = json.dumps(self.gate.spans("codingagent", False, about, [span]).entries)
        self.assertNotIn(A, sent)

    def test_every_part_of_a_score_and_an_item_is_masked(self):
        secret = SECRETS["GitHub"]
        score = {"id": "x", "name": "a", "value": secret, "metadata": {"b": secret}}
        self.assertNotIn(A, json.dumps(self.gate.scores("codingagent", "a", [score]).entries))
        item = {"id": "x", "datasetName": "d", "status": "ACTIVE", "input": secret}
        item |= {"expectedOutput": [secret], "metadata": {"b": secret}}
        self.assertNotIn(A, json.dumps(self.gate.item("codingagent", item).entries))

    def test_a_long_text_does_not_take_long(self):
        parts = ["key", "a", "-_", "|", "/", "curl ", "password:\n", " --key ", "a.b@", "cookie: "]
        parts += ['\\" ', "\\n ", "' ", "key:", " ", "\n ", "password: >\n  x\n", "\n  \n", "key: >\n"]
        for part in parts:
            started = time.monotonic()
            self.masker.text(part * (200_000 // len(part)))
            with self.subTest(part):
                self.assertLess(time.monotonic() - started, 3)


class ShortenTests(unittest.TestCase):
    def setUp(self):
        self.gate = Gate(Masker())

    def send(self, value) -> dict:
        span = Span("c" * 16, None, "step", "span", NOW, NOW, input=value, source="runs/a line 3")
        (entry,) = self.gate.spans("codingagent", False, ABOUT, [span]).entries
        return {a["key"]: a["value"].get("stringValue") for a in entry["attributes"]}

    def test_a_long_text_keeps_head_and_tail_and_says_where_the_rest_is(self):
        text = "head" + "x" * 50_000 + "tail"
        found = self.send(text)
        shown = json.loads(found["langfuse.observation.input"])
        self.assertTrue(shown.startswith("head") and shown.endswith("tail"))
        self.assertLess(len(shown), MAX_TEXT + 100)
        digest = hashlib.sha256(text.encode()).hexdigest()
        self.assertEqual(found["langfuse.observation.metadata.full_text_sha256"], digest)
        self.assertEqual(found["langfuse.observation.metadata.local_file"], "runs/a line 3")

    def test_many_short_texts_are_shortened_together(self):
        found = self.send(["x" * 1000] * 500)
        self.assertLess(len(found["langfuse.observation.input"]), MAX_FIELD)

    def test_a_short_text_is_left_alone(self):
        found = self.send("short")
        self.assertNotIn("langfuse.observation.metadata.shortened", found)

    def test_a_secret_at_the_place_of_the_cut(self):
        """Half a secret would have no known form any more."""
        secret = "nvapi-" + A
        for start in range(MAX_TEXT * 2 // 3 - 30, MAX_TEXT * 2 // 3 + 5, 3):
            text = "x" * start + " " + secret + " " + "y" * MAX_TEXT
            self.assertNotIn("nvapi", self.send(text)["langfuse.observation.input"])


class ProjectTests(MonitorTest):
    def test_only_known_projects(self):
        right = {"codingagent", "codingagent-windows", "mcp-mifosx", "DevoGraph"}
        self.assertEqual(ALLOWED, right)
        # Spelled in another way, no trial of a project could be sent.
        projects = Path(suite.__file__).with_name("projects.json").read_text("utf-8")
        self.assertEqual(set(json.loads(projects)), right)
        gate = Gate(Masker(), allowed=[*ALLOWED, "otherproject"])
        for project in ("otherproject", "Codingagent", "", None, 3, ["codingagent"]):
            with self.subTest(project):
                self.assertRaises(Refused, gate.spans, project, False, ABOUT, [])
                self.assertRaises(Refused, gate.scores, project, "a", [])
                self.assertRaises(Refused, gate.item, project, {"metadata": {}})

    def test_a_trial_of_another_project_is_refused_loudly(self):
        for number, project in enumerate(("otherproject", None, "")):
            write_whole_trial(self.runs, number=number + 1, project=project)
        write_whole_trial(self.runs, number=9)
        watcher = self.start()
        with self.listen("ERROR") as logs:
            self.assertTrue(watcher.run_once())
        self.assertEqual(sum("NOT SENT" in line for line in logs.output), 3)
        self.assertEqual(len({trace for trace, _ in self.fake.order}), 1)
        self.assertEqual(len({s["traceId"] for s in self.fake.scores.values()}), 1)
        self.assertIn("3 trials NOT SENT", watcher.describe())

    def test_a_trial_that_leaves_something_open_is_refused(self):
        trial = write_whole_trial(self.runs)
        for name in ("project", "held_back", "started"):
            meta = {key: value for key, value in trial.meta.items() if key != name}
            (trial.folder / "meta.json").write_text(json.dumps(meta), "utf-8")
            watcher = self.start()
            with self.subTest(name), self.listen("ERROR") as logs:
                watcher.run_once()
                self.assertIn(name, "\n".join(logs.output))
        self.assertEqual(self.fake.bodies, [])


class HeldBackTests(MonitorTest):
    def check(self, **meta):
        write_whole_trial(self.runs, **meta)
        watcher = self.start()
        self.assertTrue(watcher.run_once())
        self.assertEqual(self.names(), [])
        self.assertTrue(self.fake.scores)
        everything = json.dumps(list(self.fake.scores.values()))
        for word in ("Fix the bug", GOAL, "secret-name"):
            self.assertNotIn(word, everything)
        self.assertNotIn("secret-name", json.dumps(self.outbox.trials()))
        self.assertTrue(all("observationId" not in s for s in self.fake.scores.values()))

    def test_only_scores_under_a_hidden_name(self):
        self.check(task="secret-name", held_back=True)
        names = {score["metadata"]["task"] for score in self.fake.scores.values()}
        self.assertEqual(names, {suite.hide("secret-name")})

    def test_one_sign_is_enough(self):
        self.check(task="secret-name", held_back=False, dataset=suite.HELDBACK)

    def test_a_name_that_is_hidden_already_is_a_sign(self):
        self.check(task=suite.hide("secret-name"), held_back=False)

    def test_anything_but_a_clear_no_is_held_back(self):
        self.check(task="secret-name", held_back=None)

    def test_the_gate_refuses_steps_and_prompts(self):
        gate = Gate(Masker())
        with self.assertRaises(Refused):
            gate.spans("codingagent", True, ABOUT, [])
        item = {"id": "x", "metadata": {"held_back": True}, "input": {"prompt": "secret"}}
        with self.assertRaises(Refused):
            gate.item("codingagent", item)

    def test_nothing_about_it_is_logged(self):
        trial = TrialWriter(self.runs, task="secret-name", held_back=True)
        trial.agent().call("Text of the held-back task")
        trial.end({"solved": "wrong type"})
        watcher = self.start()
        with self.listen() as logs:
            watcher.run_once()
        self.assertNotIn("Text of", "\n".join(logs.output))
        self.assertNotIn("secret-name", "\n".join(logs.output))


class FindSecretsTests(MonitorTest):
    def test_from_the_settings_of_the_agent(self):
        toml = self.folder / "config.toml"
        toml.write_text('api_key = "value-one-1"\n[mcp.env]\nMY_TOKEN = "value-two-2"\nname = "plain-text"', "utf-8")
        env = self.folder / ".env"
        env.write_text("# x\nexport SOME_PASSWORD='value-three-3'\nOTHER=plain-text\n", "utf-8")
        found = find_secrets([toml, env, self.folder / "missing"])
        self.assertLessEqual({"value-one-1", "value-two-2", "value-three-3"}, found)
        self.assertNotIn("plain-text", found)

    def test_a_broken_file_is_named_without_its_content(self):
        toml = self.folder / "config.toml"
        toml.write_text('api_key = "value-one-1', "utf-8")
        with self.listen() as logs:
            find_secrets([toml])
        self.assertIn("config.toml", logs.output[0])
        self.assertNotIn("value-one-1", logs.output[0])


if __name__ == "__main__":
    unittest.main()
