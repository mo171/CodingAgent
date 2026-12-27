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
from prompts.system import TRY_IT
from safety.effects import Effects
from tests.helpers import AgentTestCase, FakeModel, finish, text, tool_call
from tests.test_files import FileTestCase
from tools.base import Tool, ToolInvocation, ToolResult
from tools.registry import create_default_registry
from tools.subagents import SubagentDefinition, SubagentTool
from workspace.checks import (
    find_checks,
    get_check_name,
    pipes_report_failures,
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

    def test_a_failure_before_a_pipe_is_reported_where_the_shell_can(self):
        cases = {
            "pytest | tail -5": True,
            "cd app && pytest 2>&1 | cat | tail -5": True,
            "pytest | grep passed": True,
            "pytest | head -5": False,  # it stops reading, which looks like a failure
            "pytest | grep -m1 x": False,
            "pytest | grep -q x | tail": False,
            "pytest": False,  # there is no pipe
        }
        with mock.patch("workspace.checks.get_shell") as shell:
            for command, expected in cases.items():
                with self.subTest(command):
                    shell.return_value.can_report_pipes = True
                    self.assertEqual(pipes_report_failures(command), expected)
                    shell.return_value.can_report_pipes = False
                    self.assertFalse(pipes_report_failures(command))


class ReportTests(AgentTestCase):
    """What the harness saw, without a verdict."""

    def setUp(self):
        super().setUp()
        self.space = Workspace(self.config())
        self.todos: list[str] = []
        self.evidence = self.make()

    def make(self):
        return Evidence(self.space, lambda: list(self.todos))

    def change(self, *files, **more):
        for file in files:
            (self.cwd / file).parent.mkdir(parents=True, exist_ok=True)
            (self.cwd / file).touch()
        self.space.facts.append(Changed(files, **more))

    def ran(self, command, exit_code=0):
        self.space.facts.append(Ran(command, exit_code))

    def test_nothing_to_report(self):
        self.ran("pytest", 1)
        self.change("README.md", "data.csv")
        self.assertEqual((self.evidence.ask(), self.evidence.report()), (None, ""))

    def test_only_what_ran_after_the_last_change_of_code(self):
        self.change("a.py")
        self.assertIn("no test, build or program ran", self.evidence.report())
        self.ran("ruff check .")
        self.change("a.py")
        self.ran("pytest -q", 1)
        self.change("README.md")
        report = self.evidence.report()
        self.assertIn("`pytest -q` (exit code 1)", report)
        self.assertNotIn("ruff", report)

    def test_the_last_result_of_each_check(self):
        self.change("a.py")
        for command, code in (("pytest", 1), ("npm test", None), ("pytest", 0)):
            self.ran(command, code)
        report = self.evidence.report()
        self.assertIn("`pytest` (exit code 0)", report)
        self.assertIn("`npm test` (stopped)", report)
        self.assertNotIn("exit code 1", report)

    def test_what_only_shows_something_is_left_out(self):
        self.change("a.py")
        for command in (
            "git status",
            "cat a.py",
            "python --version",
            "python -m py_compile a.py && echo OK",
            f"{PYTHON} -m compileall -q .",
            'python -c "import ast; ast.parse(open(\'a.py\').read())"',
            "node --check a.js",
            "bash -n run.sh",
        ):
            self.ran(command)
        self.assertIn("no test, build or program ran", self.evidence.report())

    def test_an_attempt_that_is_gone_is_no_change(self):
        self.change("a.py")
        self.change("try.py", created=("try.py",))
        self.ran("python try.py")
        (self.cwd / "try.py").unlink()
        self.space.facts.append(Changed(("try.py",)))
        self.assertIn("`python try.py` (exit code 0)", self.evidence.report())
        # A file that was there before is something else.
        (self.cwd / "a.py").unlink()
        self.space.facts.append(Changed(("a.py",)))
        self.assertIn("no test, build or program ran", self.evidence.report())

    def test_it_stays_short(self):
        self.change("a.py")
        for number in range(30):
            self.ran(f"python run{number}.py " + "x" * 500)
        report = self.evidence.report()
        self.assertLess(len(report), 1_000)
        self.assertIn("run29.py", report)
        self.assertIn("25 more", report)

    def test_syntax_errors_but_not_in_settings(self):
        self.change("a.py")
        self.space.broken["tsconfig.json"] = "line 1"
        self.assertIsNone(self.evidence.ask())
        self.space.broken["a.py"] = "line 3: oops"
        asked = [self.evidence.ask() for _ in range(4)]
        self.assertIn("a.py, line 3: oops", asked[0])
        self.assertEqual([bool(a) for a in asked], [True, True, False, False])
        self.assertIn("a.py, line 3: oops", self.evidence.report())

    def test_nobody_is_asked_for_a_proof(self):
        """It cost a fifth of all tokens and never led to a better solution. Two runs
        changed tests and code that nobody had asked about."""
        self.change("a.py")
        self.assertIsNone(self.evidence.ask())
        self.ran("pytest", 1)
        self.assertIsNone(self.evidence.ask())

    def test_only_this_run_counts(self):
        self.change("a.py")
        self.todos = ["old"]
        self.evidence = self.make()
        self.assertEqual((self.evidence.ask(), self.evidence.report()), (None, ""))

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

    async def test_the_outcome_says_what_ran(self):
        outcome, model, _ = await self.go(
            self.new_file(), self.shell(f"{PYTHON} a.py"), [text("Done")]
        )
        self.assertIn("a.py` (exit code 0)", outcome.checks)
        self.assertEqual(len(model.requests), 3)

    async def test_an_answer_is_accepted_without_a_question(self):
        outcome, model, _ = await self.go(self.new_file(), [text("Done")])
        self.assertEqual((outcome.status, outcome.answer), (Status.COMPLETED, "Done"))
        self.assertIn("no test, build or program ran", outcome.checks)
        self.assertEqual(len(model.requests), 2)

    async def test_the_last_turn_is_not_wasted_on_a_question(self):
        outcome, _, _ = await self.go(self.new_file("x = ("), [text("Done")], max_turns=2)
        self.assertEqual(outcome.answer, "Done")
        self.assertIn("a.py, line 1", outcome.checks)

    async def test_a_check_that_writes_a_report_still_counts(self):
        self.write("b.py", "open('report.py', 'w').write('x = 1')\n")
        outcome, _, _ = await self.go(
            self.new_file(), self.shell(f"{PYTHON} b.py"), [text("Done")]
        )
        self.assertIn("b.py` (exit code 0)", outcome.checks)

    async def test_changes_by_a_command_count_too(self):
        self.write("b.py", "x = 1\n")
        self.git("init", "-q")
        self.git("add", ".")
        outcome, _, _ = await self.go(self.shell("git rm -q -f b.py"), [text("Done")])
        self.assertIn("no test, build or program ran", outcome.checks)

    async def test_an_attempt_made_and_removed_by_tools(self):
        outcome, _, _ = await self.go(
            self.new_file(),
            self.new_file("print(1)\n", "try.py"),
            self.shell(f"{PYTHON} try.py"),
            self.shell("rm try.py"),
            [text("Done")],
        )
        self.assertIn("try.py` (exit code 0)", outcome.checks)

    async def test_a_question_is_answered_at_once(self):
        outcome, model, _ = await self.go(
            [tool_call("list_dir")], [text("There is nothing")]
        )
        self.assertEqual(outcome.checks, "")
        self.assertEqual(len(model.requests), 2)

    async def test_a_cut_off_answer_after_the_question_is_joined(self):
        outcome, _, _ = await self.go(
            self.new_file("x = ("),
            [text("Done")],
            [text("Not "), finish("length")],
            [text("tested")],
            [text("Not fixed")],
        )
        # The first claim is not a part of the answer.
        self.assertEqual(outcome.answer, "Not fixed")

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
        code = "import os; open('seen.txt', 'w').write(os.environ['AI_AGENT_CHECKS'])"
        hook = HookConfig(name="h", trigger="after_agent", command=f'{PYTHON} -c "{code}"')
        await self.go(
            self.new_file(), [text("a")], hooks_enabled=True, hooks=[hook]
        )
        self.assertIn("no test", (self.cwd / "seen.txt").read_text())
        trace = next((self.data / "traces").glob("*.jsonl")).read_text("utf-8")
        self.assertIn("no test", json.loads(trace.splitlines()[-1])["checks"])

    async def test_what_a_subagent_changed_counts_for_its_parent(self):
        parent = Workspace(self.config())
        model = FakeModel([self.new_file("x = ("), *[[text("Done")]] * 3])
        tool = SubagentTool(self.config(), SubagentDefinition("w", "", ""))
        with mock.patch.object(LLMClient, "get_client", return_value=model):
            result = await tool.execute(
                ToolInvocation({"goal": "write"}, self.cwd, parent)
            )
        self.assertIn("syntax errors: a.py", result.output)
        self.assertIn("a.py", parent.broken)
        self.assertEqual(parent.facts, [Changed(("a.py",), created=("a.py",))])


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
                self.assertEqual(registry.workspace.facts[0].files, ("a.py",))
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

    async def test_every_prompt_asks_to_try_what_was_asked(self):
        for short in (False, True):
            config = self.config(short_prompt=short)
            _, _, messages = await self.run_agent([[text("Hi")]], config=config)
            self.assertEqual(messages[0]["content"].count(TRY_IT), 1)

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
