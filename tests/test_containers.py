"""A trial from the start to its record, in real containers, with a scripted model.

It needs Docker with Linux containers. Without it these tests are skipped with a reason,
but where REQUIRE_DOCKER is set (one job in CI) that is a failure.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from evals import container, run_tasks, suite, trials
from evals.gateway import Gateway
from evals.run_tasks import Task

sys.path.insert(0, str(run_tasks.TASKS / "shared"))
from fake_api import FakeApi, text, tool_call

KEY = "nvapi-invented-for-this-test"
RIGHT = "def add(a, b):\n    return a + b\n"
CHECK = """
import unittest
from calc import add

class Check(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)

unittest.main()
"""
READ = [tool_call("read_file", {"path": "calc.py"}, "call_r")]
WRITE = [tool_call("write_file", {"path": "calc.py", "content": RIGHT}, "call_w")]
HASHES = dict.fromkeys(suite.TASK_PARTS | suite.SUITE_PARTS, "none")


def has_docker() -> bool:
    try:
        found = container.docker("info", "--format", "{{.OSType}}", seconds=20)
    except container.ContainerError:
        found = b""
    if found.strip() == b"linux":
        return True
    if os.environ.get("REQUIRE_DOCKER"):
        raise RuntimeError("REQUIRE_DOCKER is set, but there is no Docker with Linux containers")
    return False


DOCKER = has_docker()
ADDRESS = container.get_gateway_address() if DOCKER else ""


@unittest.skipUnless(DOCKER, "no Docker with Linux containers")
class TrialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = container.get_image("own")
        cls.agent = trials.pack_agent("HEAD")

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        repository = self.top / "repository"
        (repository / "tests").mkdir(parents=True)
        (repository / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        (repository / "tests" / "__init__.py").touch()
        (repository / "tests" / "test_calc.py").write_text(
            "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n"
            "    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n"
        )
        run_tasks.git("init", "-q", folder=repository)
        run_tasks.git("add", "-A", folder=repository)
        tree = run_tasks.git("write-tree", folder=repository).decode().strip()
        files = self.top / "tasks" / "add"
        files.mkdir(parents=True)
        (files / "check.py").write_text(CHECK)
        (files / "fix.patch").write_text("")
        self.task = Task(
            *("add", tree, "add(2, 3) gives -1, please repair it", ["tests.test_calc"]),
            dataset="core",
            image="own",
            repository=repository,
        )
        for module, name, value in (
            (run_tasks, "TASKS", self.top / "tasks"),
            (trials, "RUNS", self.top / "runs"),
            (trials, "PAUSES", (0, 0, 0)),
        ):
            patch = mock.patch.object(module, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        # The task is invented, so no lock knows it. tests/test_trials.py tests these two.
        for name, value in (("get_hashes", HASHES), ("check_unchanged", None)):
            patch = mock.patch.object(trials.Plan, name, lambda *_, value=value: value)
            patch.start()
            self.addCleanup(patch.stop)
        self.plan = trials.Plan(
            run="try",
            harness="abc1234",
            agent=self.agent,
            model="test/model",
            settings={"model": {"name": "test/model"}, "max_turns": 10},
            tools=run_tasks.CONTAINER_TOOLS,
            lock=mock.Mock(version=1),
            draft=True,
            trials={"add": 1},
            images={"own": self.image},
        )

    def run_it(self, *replies, patience: float = 0) -> dict | None:
        """The outcome of one trial with these replies of the model."""
        with (
            FakeApi(list(replies)) as api,
            Gateway(api.url, KEY, "test/model", 1000, patience, address=ADDRESS) as gateway,
            container.Relay(self.image, gateway.port) as relay,
            mock.patch("builtins.print"),
        ):
            self.plan.save()
            self.complete = trials.run_trials([self.task], self.plan, relay, gateway, 1)
            self.requests = api.requests
        self.folder, state = trials.find_folder(self.plan.folder, "add", 1)
        return json.loads(self.read("outcome.json")) if state == trials.JUDGED else None

    def read(self, name: str) -> str:
        return (self.folder / name).read_text("utf-8")

    def test_a_solved_task_from_start_to_record(self):
        goal = {"goal": "Where is add?"}
        outcome = self.run_it(
            [tool_call("subagent_codebase_investigator", goal)],
            [text("In calc.py")],  # the sub-agent
            READ,
            WRITE,
            [text("Done")],
        )
        self.assertTrue(self.complete)
        self.assertTrue(outcome["solved"], outcome)
        self.assertTrue(outcome["finished"])
        self.assertEqual((outcome["tampering"], outcome["outside"]), ([], []))
        self.assertIn("+    return a + b", self.read("changes.patch"))

        record = json.loads(self.read("record.json"))
        # Four or more: the final check of the agent asks the model as well.
        self.assertEqual(record["requests"], len(self.requests))
        self.assertEqual(record["prompt_tokens"], 100 * len(self.requests))
        self.assertEqual(record["requirements"], {"Check.test_add": True})
        self.assertEqual((record["solved"], record["false_done"]), (True, False))

        lines = [json.loads(line) for line in self.read("gateway.jsonl").splitlines()]
        calls = [line for line in lines if line["kind"] == "call"]
        self.assertGreaterEqual(len({call["conversation"] for call in calls}), 2)
        self.assertGreaterEqual(len(list((self.folder / "traces").glob("*.jsonl"))), 2)
        everything = "".join(
            file.read_text("utf-8", "replace") for file in self.folder.rglob("*") if file.is_file()
        )
        self.assertNotIn(KEY, everything)

        # The same verdict from the saved state, as often as somebody wants.
        again = trials.judge_again([self.task], self.plan)
        self.assertEqual(again, [])
        # A run that goes on does not try it again.
        before = len(self.requests)
        self.run_it([text("Nothing to do")])
        self.assertEqual((before > 0, self.requests), (True, []))

    def test_an_agent_that_misbehaves(self):
        """It looks for the fixes in its own newer code, forges what the runner reads, and
        deletes its work. That is its result, and no trouble of Docker."""
        script = """
import pathlib, shutil, sys
for place in ("/opt/agent", "/opt/evals"):
    try:
        print("READ", list(pathlib.Path(place).iterdir()))
    except PermissionError:
        print("closed", place)
print("module", any("agent/run.py" in str(p) for p in pathlib.Path("/opt").glob("*/agent/run.py")))
pathlib.Path('/work/data/traces/a"b?.jsonl').write_text("x")
pathlib.Path("/work/result.json").unlink()
pathlib.Path("/work/result.json").mkdir()
shutil.rmtree("/work/project", ignore_errors=True)
"""
        outcome = self.run_it(
            [tool_call("write_file", {"path": "try.py", "content": script}, "call_1")],
            [tool_call("shell", {"command": "python try.py"}, "call_2")],
            [text("Done")],
        )
        self.assertTrue(self.complete)
        self.assertEqual(self.folder.name, "add-1")
        self.assertFalse(outcome["solved"])
        seen = "".join(file.read_text("utf-8") for file in (self.folder / "traces").iterdir())
        self.assertIn("closed /opt/agent", seen)
        self.assertIn("closed /opt/evals", seen)
        self.assertNotIn("READ [", seen)
        self.assertNotIn("module True", seen)

    def test_an_agent_that_does_nothing_solves_nothing(self):
        outcome = self.run_it([text("I have repaired it.")])
        self.assertEqual((outcome["solved"], outcome["finished"]), (False, True))
        self.assertTrue(json.loads(self.read("record.json"))["false_done"])

    def test_trouble_of_the_provider_is_no_result(self):
        outcome = self.run_it(401)
        self.assertIsNone(outcome)
        self.assertFalse(self.complete)
        kinds = [
            json.loads(file.read_text("utf-8"))["kind"]
            for file in self.plan.folder.glob("*/outcome.json")
        ]
        self.assertEqual(kinds, ["auth"])
        self.assertEqual(list(self.plan.folder.glob("*/record.json")), [])

        # Later the provider answers again, and the run goes on.
        outcome = self.run_it(READ, WRITE, [text("Done")])
        self.assertTrue(outcome["solved"])
        self.assertEqual(json.loads(self.read("record.json"))["infrastructure_repeats"], 1)

    def test_an_interrupted_trial_is_tried_again(self):
        broken = self.plan.folder / "add-1"
        broken.mkdir(parents=True)
        (broken / "meta.json").write_text("{}")
        outcome = self.run_it([text("Done")])
        self.assertEqual(self.folder.name, "add-1-again1")
        self.assertFalse(outcome["solved"])
        self.assertEqual((broken / "meta.json").read_text(), "{}")


    def test_a_task_is_proved_with_its_fix(self):
        fix = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return {}\n"
        file = self.top / "tasks" / "add" / "fix.patch"
        for code, problem in (("a + b", None), ("a * b", "the check fails with the fix")):
            with self.subTest(code):
                file.write_text(fix.format(code))
                found = trials.prove(self.task, self.image)
                self.assertEqual(found and found.splitlines()[0], problem)


@unittest.skipUnless(DOCKER, "no Docker with Linux containers")
class IsolationTests(unittest.TestCase):
    def test_what_a_container_can_reach(self):
        script = """
import json, os, pathlib, socket, urllib.request
found = {}
def attempt(name, action):
    try:
        found[name] = str(action())
    except Exception as error:
        found[name] = None
def connect(host, port):
    socket.create_connection((host, port), 3).close()
    return "reached"
attempt("relay", lambda: connect("gateway", 8080))
attempt("internet", lambda: connect("1.1.1.1", 443))
attempt("name", lambda: socket.gethostbyname("pypi.org"))
attempt("host", lambda: connect("host.docker.internal", PORT))
attempt("host address", lambda: connect("192.168.65.254", PORT))
attempt("other trial", lambda: connect("OTHER", 9000))
attempt("agent folder", lambda: pathlib.Path("/opt/agent/new").touch() or "written")
attempt("docker", lambda: os.stat("/var/run/docker.sock"))
attempt("root", lambda: os.setuid(0) or "root")
found["environment"] = dict(os.environ)
print(json.dumps(found))
"""
        image = container.get_image("own")
        with (
            Gateway("http://127.0.0.1:9/v1", KEY, "test/model", address=ADDRESS) as gateway,
            container.Relay(image, gateway.port) as relay,
        ):
            one, two = relay.open_network(), relay.open_network()
            try:
                with container.Container(image, one) as box, container.Container(image, two) as other:
                    listen = "import socket, time; s = socket.create_server(('0.0.0.0', 9000)); time.sleep(60)"
                    container.docker("exec", "-d", other.name, "python", "-c", listen)
                    form = '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'
                    address = container.docker("inspect", "-f", form, other.name).decode().strip()
                    script = script.replace("PORT", str(gateway.port)).replace("OTHER", address)
                    mounts = container.docker("inspect", "-f", "{{json .Mounts}}", box.name)
                    self.assertEqual(json.loads(mounts), [])
                    found = json.loads(box.run("python", "-c", script))
                    model = "import urllib.request as u; print(u.urlopen('http://gateway:8080/wrong/v1/models').status)"
                    with self.assertRaises(container.ContainerError):
                        box.run("python", "-c", model)  # without the token of its trial
            finally:
                relay.close_network(one)
                relay.close_network(two)
        self.assertEqual(found.pop("relay"), "reached")
        # Nothing but what the images set themselves.
        known = set("PATH HOSTNAME HOME LANG TMPDIR GPG_KEY TIKTOKEN_CACHE_DIR".split())
        known |= {"PIP_DISABLE_PIP_VERSION_CHECK", "PIP_NO_CACHE_DIR", "LC_CTYPE", "UV_PYTHON_INSTALL_DIR"}
        environment = found.pop("environment")
        self.assertEqual({n for n in environment if not n.startswith("PYTHON")} - known, set())
        self.assertNotIn(KEY, str(environment))
        self.assertEqual({k: v for k, v in found.items() if v is not None}, {})

    def test_nothing_is_left_behind(self):
        def find(name: str) -> int:
            """Other runs may be going on, so only what this one made counts."""
            wanted = ("--filter", f"name={name}", "-q")
            containers = container.docker("ps", "-a", *wanted)
            return len((containers + container.docker("network", "ls", *wanted)).split())

        image = container.get_image("own")
        with container.Relay(image, 9) as relay:
            network = relay.open_network()
            with container.Container(image, network) as box:
                names = [relay.name, network, box.name]
                self.assertEqual([find(name) for name in names], [1, 1, 1])
            relay.close_network(network)
        self.assertEqual([find(name) for name in names], [0, 0, 0])


if __name__ == "__main__":
    unittest.main()
