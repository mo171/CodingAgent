"""What every tool tells the model about its arguments, and what it says to wrong ones.

The tools are found through the registry. A new tool without cases in tests/cases/tools.json
fails here.
"""

from dataclasses import dataclass, field
import inspect
import json
from types import SimpleNamespace
import unittest

import jsonschema

import agent.agent  # so that every module with a tool is loaded
from config.config import MCPServerConfig
from hooks.hook_system import HookSystem
from tests.helpers import AgentTestCase, load_cases
from tools.base import Tool, ToolResult
from tools.builtin import get_all_builtin_tools
from tools.check_case import CaseList, CaseShellTool, WithdrawCaseTool
from tools.mcp.mcp_tool import MCPTool
from tools.registry import ToolRegistry, create_default_registry

FINAL_CHECK = "shell of the final check"


@dataclass
class ToolCase:
    tool: str
    why: str
    arguments: dict
    error: list[str] = field(default_factory=list)  # empty: the arguments are right
    runs: bool = False  # the tool itself says what is wrong, not the check before it
    follows_schema: bool = True  # False: another form of the same, which is repaired


def get_problems(schema: dict) -> list[str]:
    """What a model, or a strict provider, could not use. `check_schema` accepts any word
    that it does not know, and a reference to nothing."""
    problems = []
    names = set(schema.get("$defs", {}))

    def look(node, place: str) -> None:
        if isinstance(node, list):
            for number, inner in enumerate(node):
                look(inner, f"{place}[{number}]")
        if not isinstance(node, dict):
            return
        reference = node.get("$ref", "")
        if reference and reference.removeprefix("#/$defs/") not in names:
            problems.append(f"{place}: {reference} leads nowhere")
        if "properties" in node:
            if missing := set(node.get("required", [])) - set(node["properties"]):
                problems.append(f"{place}: required but not described: {sorted(missing)}")
            for name, inner in node["properties"].items():
                if not {"type", "$ref", "anyOf", "enum", "allOf"} & set(inner):
                    problems.append(f"{place}.{name} has no type")
        for key, inner in node.items():
            look(inner, f"{place}.{key}")

    look(schema, "")
    if schema.get("type") != "object" or not isinstance(schema.get("properties"), dict):
        problems.append("it does not describe an object")
    return problems


class SchemaTests(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.settings = self.config(plan_mode=True)
        self.registry = create_default_registry(self.settings)
        self.tools = {tool.name: tool for tool in self.registry.get_tools()}
        cases = CaseList()
        self.tools[FINAL_CHECK] = CaseShellTool(self.settings, cases)
        self.tools["withdraw_case"] = WithdrawCaseTool(self.settings, cases)
        self.cases = load_cases("tools", ToolCase)

    async def try_out(self, case: ToolCase):
        """The result, or None if nothing speaks against the call and it did not run."""
        registry = ToolRegistry(self.settings)
        tool = self.tools[case.tool]
        registry.register(tool)
        hooks = HookSystem(self.settings)
        call = await registry.prepare(tool.name, case.arguments, self.cwd, hooks, None)
        return await registry.run(call) if case.runs else call.refusal

    def test_every_tool_has_cases(self):
        every = {*self.tools}
        self.assertEqual(sorted({case.tool for case in self.cases}), sorted(every))
        for name in every:
            with self.subTest(name):
                own = [case for case in self.cases if case.tool == name]
                self.assertTrue(any(not case.error for case in own), "no right arguments")
                self.assertTrue(any(case.error for case in own), "no wrong arguments")

    def test_no_tool_is_forgotten(self):
        """Every class of a tool in the project is one of those above."""
        known = {type(tool) for tool in self.tools.values()} | {MCPTool}
        self.assertLessEqual(set(get_all_builtin_tools()), known)

        def find(kind) -> set[type]:
            return {kind, *(k for child in kind.__subclasses__() for k in find(child))}

        own = {
            kind
            for kind in find(Tool)
            if kind.__module__.startswith(("tools.", "agent.")) and not inspect.isabstract(kind)
        }
        self.assertEqual({kind.__name__ for kind in own - known}, set())

    def test_every_schema_is_right(self):
        for name, tool in self.tools.items():
            with self.subTest(name):
                shown = tool.to_openai_schema()
                self.assertEqual(set(shown), {"name", "description", "parameters"})
                self.assertRegex(shown["name"], r"^[a-zA-Z0-9_-]{1,64}$")
                self.assertTrue(shown["description"].strip())
                self.assertEqual(json.loads(json.dumps(shown)), shown)
                jsonschema.Draft202012Validator.check_schema(shown["parameters"])
                self.assertEqual(get_problems(shown["parameters"]), [])

    def test_every_argument_is_described(self):
        # Each part of a finding is described, and a case is what the tool is about.
        clear = {("present_plan", "findings"), ("withdraw_case", "case")}
        for name, tool in self.tools.items():
            parameters = tool.to_openai_schema()["parameters"]
            for argument, about in parameters["properties"].items():
                if (name, argument) not in clear:
                    with self.subTest(name, argument=argument):
                        self.assertTrue(about.get("description", "").strip())

    async def test_right_arguments_pass(self):
        for case in self.cases:
            if case.error:
                continue
            with self.subTest(case.tool, why=case.why):
                before = json.dumps(case.arguments)
                self.assertIsNone(await self.try_out(case))
                self.assertEqual(json.dumps(case.arguments), before, "they were changed")
                schema = self.tools[case.tool].to_openai_schema()["parameters"]
                follows = jsonschema.Draft202012Validator(schema).is_valid(case.arguments)
                self.assertEqual(follows, case.follows_schema)

    async def test_wrong_arguments_say_what_is_wrong(self):
        for case in self.cases:
            if not case.error:
                continue
            with self.subTest(case.tool, why=case.why):
                result = await self.try_out(case)
                self.assertIsNotNone(result, "it was accepted")
                self.assertFalse(result.success)
                shown = result.to_model_output()
                for part in case.error:
                    self.assertIn(part, shown)
                self.assertNotIn("Internal error", shown)
                self.assertLess(len(shown), 2_000)

    async def test_numbers_that_json_does_not_have_are_refused(self):
        for name, argument in (
            ("read_file", "offset"), ("shell", "timeout"), ("background", "timeout"),
            ("grep", "context"), ("web_fetch", "timeout"), ("web_search", "max_results"),
        ):
            right = next(c for c in self.cases if c.tool == name and not c.error)
            for number in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(name, number=number):
                    wrong = ToolCase(name, "", {**right.arguments, argument: number})
                    result = await self.try_out(wrong)
                    self.assertIn(f"'{argument}'", result.error)

    def test_every_limit_is_in_the_schema(self):
        """What is refused must have been said before. The case is the nearest wrong value."""
        for case in self.cases:
            if case.error and not case.runs:
                schema = self.tools[case.tool].to_openai_schema()["parameters"]
                with self.subTest(case.tool, why=case.why):
                    follows = jsonschema.Draft202012Validator(schema).is_valid(case.arguments)
                    self.assertEqual(follows, not case.follows_schema)


class OutputTests(unittest.TestCase):
    def test_nothing_printed_is_said(self):
        for output, shown in (("", "(no output)"), (" \n\t", "(no output)"), (" a\n", " a\n")):
            with self.subTest(output):
                self.assertEqual(ToolResult.success_result(output).to_model_output(), shown)


class ServerToolTests(AgentTestCase):
    """Tools of an MCP server bring their own schema. The server checks the arguments."""

    def make(self, input_schema) -> MCPTool:
        info = SimpleNamespace(
            name="t", description="Does it", input_schema=input_schema, read_only=False
        )
        return MCPTool(self.config(), SimpleNamespace(config=MCPServerConfig(command="x")), info, "server__t")

    def test_the_schema_is_passed_on(self):
        given = {
            "type": "object",
            "properties": {"a": {"$ref": "#/$defs/A"}},
            "required": ["a"],
            "$defs": {"A": {"type": "string"}},
        }
        shown = self.make(given).to_openai_schema()["parameters"]
        self.assertEqual(shown, given)
        self.assertEqual(get_problems(shown), [])

    def test_a_tool_without_a_schema_takes_nothing(self):
        for nothing in (None, {}, {"type": "object"}):
            with self.subTest(nothing):
                shown = self.make(nothing).to_openai_schema()["parameters"]
                self.assertEqual(shown, {"type": "object", "properties": {}, "required": []})

    async def test_arguments_go_to_the_server_unchanged(self):
        sent = []

        async def call_tool(name, arguments):
            sent.append(arguments)
            return {"output": "'a' is missing", "is_error": True}

        tool = self.make({"properties": {"a": {"type": "string"}}, "required": ["a"]})
        tool._client.call_tool = call_tool
        registry = ToolRegistry(self.config())
        registry.register_mcp_tool(tool)
        hooks = HookSystem(self.config())
        result = await registry.invoke(tool.name, {"b": 1}, self.cwd, hooks, None)
        self.assertEqual(sent, [{"b": 1}])
        self.assertIn("'a' is missing", result.to_model_output())


class SchemaRuleTests(unittest.TestCase):
    def test_what_the_rules_catch(self):
        for name, schema in {
            "no object": {"type": "string"},
            "a reference to nothing": {
                "type": "object", "properties": {"a": {"$ref": "#/$defs/A"}}
            },
            "required but not there": {"type": "object", "properties": {}, "required": ["a"]},
            "no type": {"type": "object", "properties": {"a": {"description": "?"}}},
        }.items():
            with self.subTest(name):
                self.assertTrue(get_problems(schema))


if __name__ == "__main__":
    unittest.main()
