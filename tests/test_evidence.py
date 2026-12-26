import json
import sys
import unittest
from unittest import mock

from pydantic import BaseModel

from agent.evidence import Evidence
from agent.outcome import Status
from client.llm_client import LLMClient
from config.config import HookConfig
from hooks.hook_system import HookSystem
from safety.effects import Effects
from tests.helpers import AgentTestCase, FakeModel, finish, text, tool_call
from tests.test_files import FileTestCase
from tools.base import Tool, ToolInvocation, ToolResult
from tools.registry import create_default_registry
from tools.subagents import SubagentDefinition, SubagentTool
from workspace.checks import (
    Proof,
    blames_check,
    find_checks,
    get_check_name,
    read_command,
)
from workspace.workspace import Changed, Ran, Workspace

PYTHON = f'"{sys.executable}"'


class CommandTests(unittest.TestCase):
    def test_what_counts_as_a_check(self):
        cases = {
            "pytest -q tests": "pytest",
            "python -m pytest": "pytest",
            r".venv\Scripts\python.exe -m unittest tests.test_a": "unittest",
            '"C:/my tools/python3.exe" app.py --once': "python app.py",
            'python -c "import a; a.f()"': "python -c",
            "uv run pytest": "pytest",
            "npx tsc --noEmit": "tsc",
            "npm test": "npm test",
            "npm run test": "npm test",
            "DEBUG=1 cargo test": "cargo test",
            "./gradlew build": "gradlew",
            "ruff check .": "ruff",
            "node app.js": "node",
            # They show or arrange something
            "git status": None,
            "git commit -m 'x'": None,
            "ls": None,
            "cat a.py": None,
            "python --version": None,
            "pytest --collect-only": None,
            "pip install pytest": None,
            "python -m pip install x": None,
            "npm install": None,
            "ruff format .": None,
            "npx prettier -w .": None,
            "mkdir pytest": None,
        }
        for command, expected in cases.items():
            with self.subTest(command):
                self.assertEqual(get_check_name(command), expected)

    def test_when_the_exit_code_says_something(self):
        cases = {
            "pytest": Proof.CLEAR,
            "cd app && pytest": Proof.CLEAR,
            "pytest && echo ok": Proof.CLEAR,
            "pytest 2>&1": Proof.CLEAR,
            "echo start; pytest": Proof.CLEAR,
            'python -c "a; b | c"': Proof.CLEAR,
            "pytest | head -5": Proof.HIDDEN,
            "set -o pipefail; pytest | tail -5": Proof.CLEAR,
            "pytest || true": Proof.HIDDEN,
            "pytest; echo done": Proof.HIDDEN,
            "npm start &": Proof.CLEAR,
            "npm start & sleep 1": Proof.HIDDEN,
            "ls && cat a": Proof.NONE,
        }
        for command, expected in cases.items():
            with self.subTest(command):
                self.assertEqual(read_command(command)[0], expected)

    def test_a_pipe_hides_a_failure_only_where_the_shell_cannot_tell(self):
        # What the exit code proves, and if a failure must come from the check.
        cases = {
            "pytest | tail -5": (Proof.CLEAR, True),
            "cd app && pytest 2>&1 | cat | tail -5": (Proof.CLEAR, True),
            "pytest | grep passed": (Proof.CLEAR, False),  # or it found nothing
            "pytest | head -5": (Proof.HIDDEN, False),
            "pytest | grep -m1 x": (Proof.HIDDEN, False),
            "pytest | grep -q x | tail": (Proof.HIDDEN, False),
            "pytest | tail -5; echo done": (Proof.HIDDEN, False),
        }
        with mock.patch("workspace.checks.get_shell") as shell:
            for command, expected in cases.items():
                with self.subTest(command):
                    shell.return_value.can_report_pipes = True
                    found = read_command(command)[0], blames_check(command)
                    self.assertEqual(found, expected)
                    shell.return_value.can_report_pipes = False
                    self.assertEqual(read_command(command)[0], Proof.HIDDEN)


class JudgeTests(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.space = Workspace(self.config())
        self.todos: list[str] = []
        self.evidence = self.make()

    def make(self, can_check=True, checks=()):
        return Evidence(self.space, lambda: list(self.todos), can_check, list(checks))

    def change(self, *files):
        self.space.facts.append(Changed(files))

    def run_command(self, command, exit_code=0, errors=""):
        self.space.facts.append(Ran(command, exit_code, errors))

    def verified(self):
        return self.evidence.judge()[0]

    def test_nothing_to_verify(self):
        self.run_command("pytest", 1)
        self.change("README.md", "data.csv")
        self.assertIsNone(self.evidence.ask())
        self.assertEqual(self.evidence.judge(), (None, ""))

    def test_a_check_counts_only_after_the_last_change(self):
        self.change("a.py")
        self.assertFalse(self.verified())
        self.run_command("pytest")
        self.assertTrue(self.verified())
        self.change("README.md")
        self.assertTrue(self.verified())
        self.change("a.py")
        self.assertFalse(self.verified())

    def test_other_commands_prove_nothing(self):
        self.change("a.py")
        for command in ("git status", "cat a.py", "python --version"):
            self.run_command(command)
        self.run_command("pytest", None)  # a timeout
        self.assertIn("nothing was run", self.evidence.judge()[1])

    def test_another_check_does_not_make_up_for_a_failed_one(self):
        self.change("a.py")
        self.run_command("pytest", 1)
        self.run_command('python -c "print(1)"')
        self.assertIn("`pytest`", self.evidence.judge()[1])
        self.change("a.py")
        self.run_command("python -m pytest tests")
        self.assertTrue(self.verified())

    def test_a_program_that_does_not_exist_is_no_failed_check(self):
        self.change("a.py")
        for errors in (
            "'pytest' is not recognized as an internal or external command",
            "bash: pytest: command not found",
            "python.exe: No module named pytest",
        ):
            self.run_command("pytest", 1, errors)
        self.run_command("python -m unittest")
        self.assertTrue(self.verified())

    def test_valid_syntax_does_not_show_that_it_works(self):
        """Every edit is checked for that already, so it would always be "verified"."""
        for command in (
            "python -m py_compile a.py b.py && echo OK",
            f"{PYTHON} -m compileall -q .",
            'python -c "import ast; ast.parse(open(\'a.py\').read())"',
            "node --check a.js",
            "node -c a.js",
            "bash -n run.sh",
            "php -l a.php",
            "ruby -c a.rb",
        ):
            with self.subTest(command):
                self.change("a.py")
                self.run_command(command)
                self.assertFalse(self.verified())
        self.assertIn("syntax is not enough", self.evidence.ask())
        self.run_command("python -m py_compile a.py && python -m unittest")
        self.assertTrue(self.verified())

    def test_a_check_is_not_blamed_for_another_command(self):
        for command in (
            "git stash && pytest",
            "cd app && git stash && pytest 2>&1 | tail -5 && git stash pop",
            "pip install -e . && pytest",
            "pytest && git commit -m x",
            "pytest | grep passed",
        ):
            with self.subTest(command):
                self.evidence = self.make()
                self.change("a.py")
                self.run_command(command, 1)
                self.assertNotIn("check failed", self.evidence.ask())
                self.assertFalse(self.verified())
        for command in (
            "cd app && pytest",
            "echo start && pytest && echo ok",
            "git stash; pytest",
            "ruff check . && pytest",
        ):
            with self.subTest(command):
                self.evidence = self.make()
                self.change("a.py")
                self.run_command(command, 1)
                self.assertIn("check failed", self.evidence.ask())

    def test_a_hidden_exit_code_is_explained(self):
        self.change("a.py")
        self.run_command("pytest | head -3")
        self.assertIn("pipe", self.evidence.ask())
        self.assertFalse(self.verified())

    def test_syntax_errors_come_first_but_not_in_settings(self):
        self.change("a.py")
        self.run_command("pytest")
        self.space.broken["tsconfig.json"] = "line 1"
        self.assertTrue(self.verified())
        self.space.broken["a.py"] = "line 3: oops"
        self.assertIn("a.py, line 3: oops", self.evidence.ask())
        self.assertIn("a.py", self.evidence.judge()[1])

    def test_it_never_argues_without_end(self):
        self.change("a.py")
        asked = [bool(self.evidence.ask()) for _ in range(4)]
        self.assertEqual(asked, [True, False, False, False])
        asked = []
        for _ in range(4):
            self.change("a.py")
            self.run_command("pytest", 1)
            asked.append(bool(self.evidence.ask()))
        self.assertEqual(asked, [True, True, False, False])

    def test_an_answer_is_not_asked_for_twice(self):
        """It said that the failure is not its own, and changed nothing. The same note
        again would only push it to work on what nobody asked for."""
        self.change("a.py")
        self.run_command("pytest", 1)
        self.assertIn("nothing to do with your change", self.evidence.ask())
        self.run_command("pytest", 1)
        self.assertIsNone(self.evidence.ask())
        self.assertFalse(self.verified())

    def test_the_checks_of_the_project_are_named(self):
        self.evidence = self.make(checks=["make test"])
        self.change("a.py")
        self.assertIn("`make test`", self.evidence.ask())

    def test_without_a_shell_nobody_asks_but_the_truth_is_told(self):
        self.evidence = self.make(can_check=False)
        self.change("a.py")
        self.assertIsNone(self.evidence.ask())
        self.assertFalse(self.verified())

    def test_only_this_run_counts(self):
        self.change("a.py")
        self.todos = ["old"]
        self.evidence = self.make()
        self.assertIsNone(self.evidence.ask())
        self.assertIsNone(self.verified())

    def test_open_todos_are_shown_once(self):
        self.todos = ["write tests"]
        self.assertIn("- write tests", self.evidence.ask())
        self.assertIsNone(self.evidence.ask())


class RunTests(FileTestCase):
    def config(self, **settings):
        return super().config(**{"approval": "auto", **settings})

    async def go(self, *replies, **settings):
        events, model, messages = await self.run_agent(
            list(replies), config=self.config(**settings)
        )
        return events[-1].data["outcome"], model, messages

    def new_file(self, content="x = 1\n", name="a.py"):
        return [tool_call("write_file", {"path": name, "content": content})]

    def shell(self, command):
        return [tool_call("shell", {"command": command})]

    async def test_proven(self):
        outcome, model, _ = await self.go(
            self.new_file(), self.shell(f"{PYTHON} a.py"), [text("Done")]
        )
        self.assertEqual((outcome.verified, outcome.reason), (True, ""))
        self.assertEqual(len(model.requests), 3)

    async def test_asked_then_proven(self):
        outcome, model, _ = await self.go(
            self.new_file(),
            [text("All done!")],
            self.shell(f"{PYTHON} a.py"),
            [text("It runs.")],
        )
        self.assertTrue(outcome.verified)
        # The first claim is not part of the answer.
        self.assertEqual(outcome.answer, "It runs.")
        self.assertIn("nothing was run", model.requests[2]["messages"][-1]["content"])

    async def test_never_proven(self):
        outcome, model, _ = await self.go(
            self.new_file(), [text("Done")], [text("Really done")]
        )
        self.assertEqual(outcome.status, Status.COMPLETED)
        self.assertIs(outcome.verified, False)
        self.assertIn("nothing was run", outcome.reason)
        self.assertEqual(len(model.requests), 3)

    async def test_the_last_turn_is_not_wasted_on_a_question(self):
        outcome, _, _ = await self.go(self.new_file(), [text("Done")], max_turns=2)
        self.assertEqual((outcome.answer, outcome.verified), ("Done", False))

    async def test_a_check_that_writes_a_report_still_counts(self):
        self.write("b.py", "open('report.py', 'w').write('x = 1')\n")
        outcome, _, _ = await self.go(
            self.new_file(), self.shell(f"{PYTHON} b.py"), [text("Done")]
        )
        self.assertTrue(outcome.verified)

    async def test_changes_by_a_command_need_proof_too(self):
        self.write("b.py", "open('a.py', 'w').write('x = 1')\n")
        self.git("init", "-q")
        self.git("add", ".")
        outcome, _, _ = await self.go(
            self.shell("git rm -q -f b.py"), [text("Done")], [text("Done")]
        )
        self.assertIs(outcome.verified, False)

    async def test_a_question_is_answered_at_once(self):
        outcome, model, _ = await self.go(
            [tool_call("list_dir")], [text("There is nothing")]
        )
        self.assertIsNone(outcome.verified)
        self.assertEqual(len(model.requests), 2)

    async def test_a_cut_off_answer_after_the_question_is_joined(self):
        outcome, _, _ = await self.go(
            self.new_file(), [text("Done")], [text("Not "), finish("length")], [text("tested")]
        )
        self.assertEqual(outcome.answer, "Not tested")

    async def test_the_list_of_todos(self):
        def todos(*states):
            items = [{"content": f"step {n}", "status": s} for n, s in enumerate(states)]
            return [tool_call("todos", {"items": items})]

        outcome, model, messages = await self.go(
            todos("completed", "in_progress", "pending"),
            [text("Done")],
            todos("completed", "completed", "completed"),
            [text("Now done")],
        )
        self.assertIn("- step 1\n- step 2", model.requests[2]["messages"][-1]["content"])
        results = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertEqual(results[0], "[x] step 0\n[>] step 1\n[ ] step 2")
        self.assertEqual(outcome.answer, "Now done")

    async def test_a_hook_and_the_trace_learn_it(self):
        code = "import os; open('seen.txt', 'w').write(os.environ['AI_AGENT_VERIFIED'])"
        hook = HookConfig(name="h", trigger="after_agent", command=f'{PYTHON} -c "{code}"')
        await self.go(
            self.new_file(), [text("a")], [text("b")], hooks_enabled=True, hooks=[hook]
        )
        self.assertEqual((self.cwd / "seen.txt").read_text(), "no")
        trace = next((self.data / "traces").glob("*.jsonl")).read_text("utf-8")
        self.assertIs(json.loads(trace.splitlines()[-1])["verified"], False)

    async def test_what_a_subagent_changed_counts_for_its_parent(self):
        parent = Workspace(self.config())
        model = FakeModel([self.new_file("x = ("), *[[text("Done")]] * 3])
        tool = SubagentTool(self.config(), SubagentDefinition("w", "", ""))
        with mock.patch.object(LLMClient, "get_client", return_value=model):
            result = await tool.execute(
                ToolInvocation({"goal": "write"}, self.cwd, parent)
            )
        self.assertIn("Not verified: syntax errors in a.py", result.output)
        self.assertIn("a.py", parent.broken)
        self.assertEqual(parent.facts, [Changed(("a.py",))])


class NoParams(BaseModel):
    pass


class SilentWriter(Tool):
    """Like a tool of an MCP server: nobody knows what it does."""

    name = "silent"
    description = "Writes a file and does not say so"
    schema = NoParams
    declared = Effects(unknown=True)

    def effects(self, params, cwd):
        return self.declared

    async def execute(self, invocation):
        (invocation.cwd / "a.py").write_text("x = (")
        return ToolResult.success_result("ok")


class OpaqueToolTests(AgentTestCase):
    async def test_what_an_opaque_tool_changed_is_noticed(self):
        config = self.config()
        for effects in (Effects(unknown=True), Effects(network=True, opaque=True)):
            with self.subTest(effects):
                (self.cwd / "a.py").unlink(missing_ok=True)
                registry = create_default_registry(config)
                tool = SilentWriter(config)
                tool.declared = effects
                registry.register(tool)
                await registry.invoke("silent", {}, self.cwd, HookSystem(config), None)
                self.assertEqual(registry.workspace.facts, [Changed(("a.py",))])
                self.assertIn("a.py", registry.workspace.broken)


class FindChecksTests(FileTestCase):
    def found(self) -> list[str]:
        return find_checks(self.cwd)

    def test_nothing_known(self):
        self.write("a.py", "")
        self.assertEqual(self.found(), [])

    def test_projects(self):
        scripts = {"test": "vitest", "lint": "eslint .", "dev": "vite"}
        self.write("web/package.json", json.dumps({"scripts": scripts}))
        self.write("web/pnpm-lock.yaml", "")
        self.write("api/requirements.txt", "fastapi\npytest\n")
        self.write("api/tests/test_a.py", "")
        self.write("scripts/test_tool.py", "")  # no project
        self.assertEqual(
            self.found(),
            [
                "cd api && python -m pytest",
                "cd web && pnpm run test",
                "cd web && pnpm run lint",
            ],
        )

    def test_python(self):
        self.write("tests/test_a.py", "")
        self.assertEqual(self.found(), ["python -m unittest"])
        self.write("pyproject.toml", "[tool.pytest.ini_options]\n[tool.ruff]\n")
        self.assertEqual(self.found(), ["python -m pytest", "python -m ruff check ."])

    def test_others(self):
        self.write("Cargo.toml", "")
        self.write("package.json", '{"scripts": {"test": "echo no test specified"}}')
        self.assertEqual(self.found(), ["cargo test"])

    def test_a_makefile_only_if_nothing_else_is_known(self):
        self.write("Makefile", "VAR := 1\ntest: build\n\tpytest\nbuild:\n")
        self.assertEqual(self.found(), ["make test"])

    def test_damaged_files_do_no_harm(self):
        self.write("package.json", "[1")
        self.write("pyproject.toml", "= =")
        self.assertEqual(self.found(), [])

    async def test_they_are_in_the_prompt_and_can_be_set(self):
        self.write("Cargo.toml", "")
        for settings, expected in (({}, "`cargo test`"), ({"checks": ["mine"]}, "`mine`")):
            for short in (False, True):
                with self.subTest(expected, short=short):
                    config = self.config(short_prompt=short, **settings)
                    _, _, messages = await self.run_agent([[text("Hi")]], config=config)
                    self.assertIn(expected, messages[0]["content"])

    async def test_the_short_prompt_is_short_and_keeps_what_users_wrote(self):
        self.write("AGENTS.md", "")
        config = self.config(
            short_prompt=True, developer_instructions="RULE-1", user_instructions="RULE-2"
        )
        _, _, messages = await self.run_agent([[text("Hi")]], config=config)
        prompt = messages[0]["content"]
        self.assertLess(len(prompt), 4_000)
        for part in ("RULE-1", "RULE-2", "Shell", self.cwd.as_posix()):
            self.assertIn(part, prompt.replace("\\", "/"))
