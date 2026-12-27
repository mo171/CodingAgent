"""Plan mode: nothing changes, the plan fits the project, and the work fits the plan."""

import asyncio
import copy
import json
from pathlib import Path
import random
from unittest import mock

import click.testing

from agent.agent import Agent
from agent.plan import Plan, find_problems
from config.config import ApprovalPolicy
from context.summary import write_summary
import main
from safety.approval import ApprovalManager, Verdict
from safety.effects import Effects
from tests.helpers import AgentTestCase, FakeModel, text, tool_call
from tests.test_cli import CliTestCase
from workspace.workspace import Workspace

CODE = "def total(items):\n    return sum(items)\n"
USER = "from shop import total\n\nprint(total([1]))\n"

PLAN = {
    "goal": "total() accepts a discount",
    "findings": [{"fact": "total() only adds", "place": "shop.py:1"}],
    "approach": "An optional parameter, so no caller changes",
    "rejected": ["A second function: two places for one rule"],
    "steps": [
        {
            "title": "Add the parameter",
            "files": [
                {
                    "path": "shop.py",
                    "action": "change",
                    "what": "total(items, discount=0)",
                    "symbols": ["total"],
                }
            ],
            "check": "python -c 'import shop'",
        }
    ],
    "cases": [{"when": "total([10], 0.5)", "then": "5"}],
    "unaffected": ["app.py: calls it without a discount"],
}


def plan(**changes) -> dict:
    return {**copy.deepcopy(PLAN), **changes}


def change(path="shop.py", action="change", symbols=(), what="x") -> dict:
    return {"path": path, "action": action, "what": what, "symbols": list(symbols)}


def steps(*changes) -> list[dict]:
    return [{"title": f"Step {n}", "files": [c], "check": "run it"} for n, c in enumerate(changes)]


def present(id="p", index=0, **changes):
    return [tool_call("present_plan", plan(**changes), id=id, index=index)]


def read(name="shop.py"):
    return [tool_call("read_file", {"path": name}, id=f"r_{name}")]


def edit(id="e", index=0, new="    return 0"):
    arguments = {"path": "shop.py", "old_string": "    return sum(items)", "new_string": new}
    return [tool_call("edit", arguments, id=id, index=index)]


class PlanTestCase(AgentTestCase):
    def setUp(self):
        super().setUp()
        (self.cwd / "shop.py").write_text(CODE, encoding="utf-8")
        (self.cwd / "app.py").write_text(USER, encoding="utf-8")

    async def talk(self, *replies, answers=None, config=None, approve=True, prompts=("Do it",)):
        self.asked, self.approvals = [], []
        left = list(answers or [])

        def answer(question):
            self.asked.append(question)
            return left.pop(0)

        def confirm(confirmation):
            self.approvals.append(confirmation)
            return approve

        self.model = FakeModel(list(replies))
        self.settings = config or self.config(plan_mode=True)
        callback = None if answers is None else answer
        async with Agent(self.settings, confirm, callback) as agent:
            self.session = agent.session
            agent.session.client._client = self.model
            for prompt in prompts:
                events = [event async for event in agent.run(prompt)]
            messages = agent.session.conversation.messages()
        self.outcome = events[-1].data["outcome"]
        self.results = [m["content"] for m in messages if m["role"] == "tool"]

    def tools_of(self, request: int) -> set[str]:
        return {t["function"]["name"] for t in self.model.requests[request]["tools"]}

    def system(self, request: int) -> str:
        return self.model.requests[request]["messages"][0]["content"]


class PermissionTests(PlanTestCase):
    def judge(self, policy=ApprovalPolicy.YOLO, planning=True, **effects):
        config = self.config(approval=policy, plan_mode=planning)
        manager = ApprovalManager(config, scratch=self.root / "scratch")
        return manager.authorize(Effects(**effects))

    def test_nothing_that_changes_the_project_runs_in_any_mode(self):
        for policy in ApprovalPolicy:
            for path in (self.cwd / "a.py", self.root / "outside.py"):
                with self.subTest(policy=policy, path=path):
                    decision = self.judge(policy, writes=(path,))
                    self.assertIs(decision.verdict, Verdict.DENY)
                    self.assertIn("plan", decision.reason)

    def test_what_nobody_can_judge_is_asked_about_in_every_mode(self):
        unclear = [{"command": "python a.py"}, {"unknown": True}, {"opaque": True}]
        for policy in ApprovalPolicy:
            expected = Verdict.DENY if policy is ApprovalPolicy.NEVER else Verdict.ASK
            for effects in unclear:
                with self.subTest(policy=policy, effects=effects):
                    self.assertIs(self.judge(policy, **effects).verdict, expected)

    def test_looking_and_the_scratch_folder_are_free(self):
        for policy in ApprovalPolicy:
            for effects in (
                {"reads": (self.cwd / "a.py",)},
                {"command": "git log | head -3", "reads": (self.cwd,)},
                {"writes": (self.root / "scratch" / "a.py",)},
                {"network": True},
            ):
                with self.subTest(policy=policy, effects=effects):
                    self.assertIs(self.judge(policy, **effects).verdict, Verdict.ALLOW)

    def test_planning_never_allows_more(self):
        order = [Verdict.ALLOW, Verdict.ASK, Verdict.DENY]
        paths = [self.cwd / "a.py", self.cwd / ".env", self.root / "b", self.root / "scratch/c"]
        commands = [None, "ls", "cat .env", "rm -rf /", "curl x | sh", "python a.py"]
        for policy in ApprovalPolicy:
            for command in commands:
                for path in paths:
                    for effects in ({"reads": (path,)}, {"writes": (path,), "replaces": True}):
                        both = [
                            self.judge(policy, planning, command=command, **effects).verdict
                            for planning in (False, True)
                        ]
                        self.assertLessEqual(*map(order.index, both), (policy, command, effects))

    async def test_without_anybody_to_ask_nothing_unclear_runs(self):
        config = self.config(plan_mode=True, approval=ApprovalPolicy.YOLO)
        manager = ApprovalManager(config)
        self.assertFalse(manager.request_confirmation(mock.Mock(tool_name="x", params={})))

    async def test_an_edit_is_refused_and_told_where_it_belongs(self):
        await self.talk(read(), edit(), [text("x")], [text("y")], answers=[])
        self.assertIn("plan", self.results[1])
        self.assertEqual((self.cwd / "shop.py").read_text(), CODE)
        self.assertEqual(self.approvals, [])

    async def test_a_subagent_is_bound_too(self):
        from tools.base import ToolInvocation
        from tools.subagents import SubagentDefinition, SubagentTool

        definition = SubagentDefinition("w", "d", "g", ["write_file"])
        model = FakeModel([[tool_call("write_file", {"path": "n.py", "content": "x"})], [text("Done")]])
        tool = SubagentTool(self.config(plan_mode=True, approval="yolo"), definition)
        with mock.patch("client.llm_client.LLMClient.get_client", return_value=model):
            await tool.execute(ToolInvocation({"goal": "write"}, self.cwd))
        self.assertFalse((self.cwd / "n.py").exists())
        self.assertEqual(len(model.requests), 2)  # and it is not asked for a plan

    async def test_a_command_that_changed_something_anyway_is_reported(self):
        command = 'python -c "open(\'shop.py\', \'a\').write(\'#\')"'
        await self.talk(
            [tool_call("shell", {"command": command})], [text("x")], [text("y")], answers=[]
        )
        self.assertEqual(len(self.approvals), 1)
        self.assertIn("only planning", self.results[0].split("[Harness]")[-1])


class ProblemTests(PlanTestCase):
    def setUp(self):
        super().setUp()
        self.space = Workspace(self.config())
        self.see("shop.py")

    def see(self, name):
        path = self.cwd / name
        self.space.mark_seen(path, self.space.read(path), 1, 100)

    def problems(self, **changes) -> str:
        return "\n".join(find_problems(Plan(**plan(**changes)), self.space).values())

    def test_a_good_plan_has_none(self):
        self.assertEqual(self.problems(), "")

    def test_files_that_do_not_fit(self):
        for wrong, expected in (
            (change("missing.py"), "missing.py does not exist"),
            (change("missing.py", "delete"), "missing.py does not exist"),
            (change("app.py", "create"), "app.py already exists"),
            (change("../x.py", "create"), "outside the project"),
            (change("app.py"), "not read app.py"),
        ):
            with self.subTest(wrong):
                self.assertIn(expected, self.problems(steps=steps(wrong)))

    def test_later_steps_know_the_earlier_ones(self):
        fine = steps(change("new.py", "create"), change("new.py"), change("new.py", "delete"))
        self.assertEqual(self.problems(steps=fine), "")
        wrong = steps(change("shop.py", "delete"), change("shop.py"))
        self.assertIn("shop.py does not exist", self.problems(steps=wrong))

    def test_places_that_do_not_exist(self):
        for place, fine in (
            ("shop.py", True), ("shop.py:2", True), ("shop.py:1-2", True),
            ("shop.py:1,2", True), ("`shop.py: total`", True), ("shop.py:1, app.py:3", True),
            ("shop.py: total, app.py", True), ("shop.py: a.b, total", True), (".", True),
            ("shop.py:1,99", False), ("shop.py, src/gone.py:1", False),
            ("shop.py:99", False), ("gone.py:1", False), ("shop.py:2-99", False),
        ):
            with self.subTest(place):
                found = self.problems(findings=[{"fact": "f", "place": place}])
                self.assertEqual(found == "", fine, found)

    def test_who_uses_a_function_must_not_be_forgotten(self):
        found = self.problems(unaffected=[])
        self.assertIn("app.py", found)
        self.assertIn("total", found)
        self.see("app.py")
        both = steps(change("shop.py", symbols=["total"]), change("app.py"))
        self.assertEqual(self.problems(unaffected=[], steps=both), "")

    def test_a_function_that_does_not_exist(self):
        found = self.problems(steps=steps(change(symbols=["totl"])))
        self.assertIn("no totl", found)
        self.assertIn("total", found)

    def test_a_constant_or_a_new_field_is_no_problem(self):
        (self.cwd / "shop.py").write_text(f"class Shop:\n    LIMIT = 3\n\n\n{CODE}")
        (self.cwd / "app.py").write_text("from shop import Shop\n\nShop()\n")
        self.see("shop.py")
        fine = steps(change(symbols=["Shop.LIMIT", "Shop"]))
        self.assertEqual(self.problems(steps=fine, unaffected=[]), "")

    def test_the_same_in_another_form(self):
        """All of this was sent by a real model."""
        expected = Plan(**plan(assumptions=["Euro"], unaffected=["app.py - no discount"]))
        read = Plan(
            **plan(
                steps=json.dumps(PLAN["steps"]),
                rejected=PLAN["rejected"][0],
                assumptions=[{"text": "Euro"}],
                unaffected=[{"path": "app.py", "why": "no discount"}],
                cases=[{"when": "total([10], 0.5)", "then": 5}],
            )
        )
        self.assertEqual(read, expected)
        self.assertEqual(Plan(**plan(not_included="", rejected="[]")).rejected, [])

    def test_a_project_with_tests_needs_one(self):
        (self.cwd / "test_shop.py").write_text("import shop\n", encoding="utf-8")
        self.assertIn("test", self.problems())
        with_test = [*PLAN["steps"], *steps(change("test_more.py", "create"))]
        self.assertEqual(self.problems(steps=with_test), "")
        (self.cwd / "a.md").write_text("x\n", encoding="utf-8")
        self.see("a.md")
        self.assertEqual(self.problems(steps=steps(change("a.md"))), "")

    def test_a_binary_file_cannot_be_read_first(self):
        (self.cwd / "a.png").write_bytes(b"\0\1")
        self.assertEqual(self.problems(steps=steps(change("a.png"))), "")

    def test_the_plan_can_be_read(self):
        shown = Plan(**PLAN).show()
        for part in ("discount", "shop.py:1", "1. ", "`shop.py`", "total([10], 0.5)", "A second"):
            self.assertIn(part, shown)

    async def test_a_broken_list_is_named_as_what_it_is(self):
        wrong = plan(steps='[{"title": "A"}, "symbols": []}]')
        result = await self.invoke("present_plan", wrong, config=self.config(plan_mode=True))
        self.assertIn("'steps'", result.error)
        self.assertIn("not text", result.error)

    async def test_an_incomplete_plan_is_refused(self):
        for wrong in (plan(steps=[]), plan(cases=[]), plan(goal=" ")):
            result = await self.invoke("present_plan", wrong, config=self.config(plan_mode=True))
            self.assertIn("Invalid parameters", result.error)


class FlowTests(PlanTestCase):
    async def test_outside_plan_mode_nothing_of_it_is_there(self):
        await self.talk([text("Hi")], config=self.config(), answers=[])
        self.assertNotIn("present_plan", json.dumps(self.model.requests[0]))
        self.assertNotIn("Plan mode", self.system(0))

    async def test_a_plan_is_approved_and_carried_out(self):
        await self.talk(
            read(),
            present(),
            edit(),
            [text("Done")],
            [text("total([10], 0.5) gave 5")],
            answers=["Start the work"],
        )
        self.assertIn("present_plan", self.tools_of(1))
        self.assertNotIn("present_plan", self.tools_of(2))
        self.assertIn("Plan mode", self.system(1))
        self.assertNotIn("Plan mode", self.system(2))
        self.assertIn("discount", self.asked[0].details)
        self.assertNotEqual((self.cwd / "shop.py").read_text(), CODE)
        # The steps became the to-do list, and the promised cases are asked about once.
        note = self.model.requests[4]["messages"][-1]["content"]
        self.assertIn("- Add the parameter", note)
        self.assertIn("total([10], 0.5)", note)
        self.assertEqual(len(self.model.requests), 5)
        self.assertTrue(self.outcome.completed)

    async def test_the_user_hears_where_the_work_left_the_plan(self):
        two = [*PLAN["steps"], *steps(change("more.py", "create"))]
        write = [tool_call("write_file", {"path": "other.py", "content": "x = 1"})]
        await self.talk(
            read(), present(steps=two), edit(), write, [text("Done")], [text("Done")],
            answers=["Start the work"],
        )
        self.assertIn("Planned but not changed: more.py", self.outcome.checks)
        self.assertIn("Changed but not planned: other.py", self.outcome.checks)

    async def test_problems_go_back_before_the_user_sees_the_plan(self):
        await self.talk(present(), read(), present(), [text("x")], answers=[None])
        self.assertIn("not read shop.py", self.results[0])
        self.assertEqual(len(self.asked), 1)
        self.assertNotIn("not read", self.asked[0].details)

    async def test_a_problem_that_stays_is_shown_to_the_user(self):
        await self.talk(present(), present(), [text("x")], answers=[None])
        self.assertEqual(len(self.asked), 1)
        self.assertIn("not read shop.py", self.asked[0].details)

    async def test_the_same_problem_in_other_words_is_not_told_again(self):
        places = [[{"fact": "f", "place": f"gone{n}.py"}] for n in range(2)]
        await self.talk(
            read(), *(present(findings=p) for p in places), [text("x")], answers=[None]
        )
        self.assertEqual(len(self.asked), 1)
        self.assertIn("gone1.py", self.asked[0].details)

    async def test_the_user_wants_something_else(self):
        await self.talk(
            read(), present(), present(goal="Better"), [text("x")],
            answers=["use percent", None],
        )
        self.assertIn("use percent", self.results[1])
        self.assertIn("Better", self.asked[1].details)
        self.assertTrue(self.settings.plan_mode)

    async def test_yes_is_enough(self):
        for answer in ("yes", "Y", "ok"):
            await self.talk(read(), present(), [text("x")], answers=[answer])
            self.assertFalse(self.settings.plan_mode, answer)

    async def test_no_answer_keeps_plan_mode(self):
        for answer in (None, "no"):
            await self.talk(read(), present(), edit(), [text("x")], answers=[answer])
            self.assertTrue(self.settings.plan_mode)
            self.assertEqual((self.cwd / "shop.py").read_text(), CODE)

    async def test_a_change_in_the_same_reply_as_the_plan_waits(self):
        reply = [*present(), *edit(index=1)]
        await self.talk(read(), reply, [text("x")], [text("y")], answers=["Start the work"])
        self.assertEqual((self.cwd / "shop.py").read_text(), CODE)

    async def test_a_plan_in_plain_text_is_sent_back_once(self):
        await self.talk([text("1. do this")], [text("Only a question")], answers=[])
        self.assertIn("present_plan", self.model.requests[1]["messages"][-1]["content"])
        self.assertTrue(self.outcome.completed)

    async def test_in_a_script_the_plan_is_the_result(self):
        await self.talk(read(), present(), [text("Here it is")])
        self.assertIn("Nobody can approve", self.results[1])
        self.assertTrue(self.settings.plan_mode)
        self.assertEqual(len(self.model.requests), 3)

    async def test_the_plan_is_kept_in_a_file(self):
        await self.talk(
            read(), present(), present(goal="Second version"), [text("x")], answers=["more", None]
        )
        files = list((self.data / "plans").iterdir())
        self.assertEqual(len(files), 1)
        self.assertIn("Second version", files[0].read_text("utf-8"))

    async def test_a_second_opinion_comes_back_to_the_model(self):
        seen = []

        async def review(tool, invocation):
            seen.append(invocation.params["goal"])
            from tools.base import ToolResult

            return ToolResult.success_result("Step 1 forgets app.py")

        with mock.patch("tools.subagents.SubagentTool.execute", review):
            await self.talk(
                read(), present(), present(), [text("x")],
                answers=["Get a second opinion first", None],
            )
        self.assertIn("Do it", seen[0])  # the request in the words of the user
        self.assertIn("discount", seen[0])
        self.assertIn("forgets app.py", self.results[1])
        self.assertTrue(self.settings.plan_mode)

    async def test_a_summary_keeps_the_approved_plan(self):
        await self.talk(read(), present(), [text("x")], answers=["Start the work"])
        log = self.session.conversation.log
        summary = write_summary("S", log, len(log), [], 6_000, self.session.plan.show())
        self.assertIn("total(items, discount=0)", summary)

    async def test_the_cases_are_not_asked_about_again_later(self):
        await self.talk(
            read(), present(), edit(),
            [tool_call("todos", {"items": []})], [text("Done")], [text("All tried")],
            [text("Hello")],
            answers=["Start the work"], prompts=("Do it", "Thanks"),
        )
        self.assertIsNone(self.session.plan)
        self.assertEqual(len(self.model.requests), 7)


class RandomPlanTests(PlanTestCase):
    async def test_whatever_the_model_tries_nothing_changes_before_the_yes(self):
        """Random calls, answers and modes. The files are compared before each request."""
        started = changed = 0
        for seed in range(40):
            chance = random.Random(seed)
            answers = [None, "no", "change it", "Start the work"]
            approved = False
            before = self.look()

            def answer(question):
                nonlocal approved
                given = chance.choice(answers)
                approved = approved or given == "Start the work"
                return given

            def reply(request, chance=chance):
                if not approved:
                    self.assertEqual(self.look(), before, f"seed {seed}")
                if len(model.requests) > 8:
                    return [text("Done")]
                calls = []
                for index in range(chance.choice([1, 2, 3])):
                    kind = chance.choice(["read", "edit", "write", "shell", "plan", "plan"])
                    if kind == "read":
                        calls += read()
                    elif kind == "edit":
                        calls += edit(new=f"    return {len(model.requests)}{index}")
                    elif kind == "write":
                        name = f"n{seed}_{len(model.requests)}_{index}.py"
                        calls += [tool_call("write_file", {"path": name, "content": "x"})]
                    elif kind == "shell":
                        calls += [tool_call("shell", {"command": f"echo 1 > s{seed}.txt"})]
                    else:
                        calls += present()
                for index, call in enumerate(calls):
                    call.choices[0].delta.tool_calls[0].index = index
                    call.choices[0].delta.tool_calls[0].id = f"{len(model.requests)}_{index}"
                return calls

            config = self.config(plan_mode=True, approval=chance.choice(list(ApprovalPolicy)))
            model = FakeModel(reply)
            async with Agent(config, lambda _: False, answer) as agent:
                agent.session.client._client = model
                # Asking git for the files again and again would take most of the time.
                with (
                    mock.patch("tools.search.usages.list_files", return_value=["shop.py"]),
                    mock.patch("agent.plan.list_files", return_value=["shop.py"]),
                ):
                    events = [event async for event in agent.run("Do it")]
            self.assertNotIn("Internal error", events[-1].data["outcome"].reason)
            if not approved:
                self.assertEqual(self.look(), before, f"seed {seed}")
            started += approved
            changed += self.look() != before
        # Otherwise this test would prove nothing.
        self.assertGreater(started, 5)
        self.assertGreater(changed, 3)

    def look(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.cwd.iterdir() if p.is_file()}


class CommandTests(CliTestCase):
    async def send(self, command, *answers) -> str:
        start = len(self.output.getvalue())
        with mock.patch.object(self.cli.tui.console, "input", side_effect=list(answers)):
            await self.cli._handle_command(command)
        return self.output.getvalue()[start:]

    def simple(self, **more):
        (self.cwd / "shop.py").write_text(CODE, encoding="utf-8")
        return present(unaffected=[], **more)

    async def test_plan_with_a_request_plans_and_starts(self):
        agent = await self.start(read(), self.simple(), edit(), [text("Done")], [text("Done")])
        output = await self.send("/plan give a discount", "a")
        self.assertIn("An optional parameter", output)
        self.assertFalse(self.settings.plan_mode)
        self.assertNotEqual((self.cwd / "shop.py").read_text(), CODE)
        self.assertIsNotNone(agent.session.plan)

    async def test_switching_on_and_off(self):
        await self.start([text("Hi")])
        await self.send("/plan")
        self.assertTrue(self.settings.plan_mode)
        self.assertIn("plan", self.cli._get_prompt())
        await self.send("/act")
        self.assertFalse(self.settings.plan_mode)
        self.assertNotIn("plan", self.cli._get_prompt())

    async def test_the_last_plan_can_be_started_later(self):
        await self.start(read(), self.simple(), [text("Ok")], edit(), [text("Done")], [text("Done")])
        await self.send("/plan give a discount", "")
        self.assertEqual((self.cwd / "shop.py").read_text(), CODE)
        await self.send("/plan go")
        self.assertNotEqual((self.cwd / "shop.py").read_text(), CODE)

    async def test_clear_forgets_what_was_agreed(self):
        agent = await self.start(read(), self.simple(), [text("x")], [text("Hi")], [text("Hi")])
        await self.send("/plan give a discount", "a")
        self.assertTrue(agent.session.open_todos)
        await self.send("/clear")
        self.assertEqual((agent.session.open_todos, agent.session.plan), ([], None))
        self.assertEqual(agent.session.tool_registry.workspace.requests, [])

    async def test_there_is_nothing_to_start(self):
        await self.start()
        self.assertIn("no plan", (await self.send("/plan go")).lower())
        self.assertFalse(self.settings.plan_mode)

    async def test_the_plan_survives_save_and_resume(self):
        agent = await self.start(read(), self.simple(), [text("x")])
        await self.send("/plan give a discount", "a")
        await self.send("/save")
        old = agent.session
        await self.send(f"/resume {old.session_id}")
        self.assertIsNot(agent.session, old)
        self.assertEqual(agent.session.plan.goal, PLAN["goal"])

    async def test_a_script_prints_the_plan_and_changes_nothing(self):
        replies = [read(), self.simple(), [text("Here it is")]]
        model = FakeModel(replies)
        with mock.patch("client.llm_client.LLMClient.get_client", return_value=model):
            result = await asyncio.to_thread(
                click.testing.CliRunner().invoke,
                main.main,
                ["give a discount", "--plan", "--cwd", str(self.cwd)],
            )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("An optional parameter", self.output.getvalue() + result.output)
        self.assertEqual((self.cwd / "shop.py").read_text(), CODE)
