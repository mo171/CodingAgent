"""What a model writes into a call: read, repaired or refused, but never guessed.

Three jobs, each tested alone. Parsing (client/response.py) makes an object of the text or
says that it is none. Repair (utils/lenient.py) accepts another form of the same thing.
Reading the text of commands and places decides what the call means.
"""

from dataclasses import dataclass
import json
import random
import tempfile
import unittest
from pathlib import Path

from pydantic import BaseModel, ValidationError

from client.response import RAW_ARGUMENTS_KEY, parse_tool_call_arguments
from safety.commands import is_dangerous_command, is_forbidden_command, is_safe_command
from tests.helpers import CASES, AgentTestCase, load_cases
from tools.check_case import _simplify
from utils.lenient import Line, Rows, to_line, to_list
from workspace.checks import get_check_name, split_command


@dataclass
class ArgumentCase:
    why: str
    raw: str
    value: dict | None = None
    refused: bool = False


@dataclass
class LenientCase:
    why: str
    kind: str
    value: object
    read: object = None
    error: str | None = None


@dataclass
class CommandCase:
    why: str
    command: str
    safe: bool
    dangerous: bool = False
    forbidden: bool = False
    check: str | None = "not said"
    parts: list[str] | None = None


class OneLine(BaseModel):
    field: Line


class SomeRows(BaseModel):
    field: Rows[Line]


class ParseTests(unittest.TestCase):
    def test_every_form(self):
        for case in load_cases("arguments", ArgumentCase):
            with self.subTest(case.why):
                self.assertNotEqual(case.value is None, case.refused is False, "say one of them")
                expected = {RAW_ARGUMENTS_KEY: case.raw} if case.refused else case.value
                read = parse_tool_call_arguments(case.raw)
                self.assertEqual(read, expected)
                self.assertEqual(list(read), list(expected))

    def test_a_call_that_is_cut_is_never_whole(self):
        """At every place. The beginning of a call says something else than the call."""
        for case in load_cases("arguments", ArgumentCase):
            whole = case.raw.strip()
            if case.refused or not whole:
                continue
            for place in range(1, len(whole)):
                with self.subTest(whole[:place]):
                    read = parse_tool_call_arguments(whole[:place])
                    self.assertEqual(read, {RAW_ARGUMENTS_KEY: whole[:place]})

    def test_what_is_refused_is_never_empty(self):
        """{} would run a tool that needs no arguments, as if all were fine."""
        choose = random.Random(1)
        letters = "{}[]\",:1a \\\nnul"
        for _ in range(3_000):
            raw = "".join(choose.choices(letters, k=choose.randint(1, 8)))
            try:
                meant = json.loads(raw)
            except ValueError:
                meant = None
            read = parse_tool_call_arguments(raw)
            if isinstance(meant, dict):
                self.assertEqual(read, meant, raw)
            else:
                self.assertEqual(read, {RAW_ARGUMENTS_KEY: raw})

    def test_any_object_survives(self):
        choose = random.Random(2)

        def make(depth: int):
            kinds = ["text", "number", "none"] + ["list", "object"] * (depth > 0)
            kind = choose.choice(kinds)
            if kind == "text":
                return "".join(chr(choose.choice((9, 34, 92, 101, 233, 8232, 128075))) for _ in range(4))
            if kind == "number":
                return choose.choice((0, -1, 1.5, 10**30, True))
            if kind == "none":
                return None
            if kind == "list":
                return [make(depth - 1) for _ in range(choose.randint(0, 3))]
            return {f"k{n}": make(depth - 1) for n in range(choose.randint(0, 3))}

        for _ in range(500):
            value = {"a": make(4)}
            for ascii_only in (True, False):
                raw = json.dumps(value, ensure_ascii=ascii_only)
                self.assertEqual(parse_tool_call_arguments(raw), value)

    def test_numbers_that_json_does_not_have(self):
        """Acceptable: Python reads them, and every number of a tool has limits that
        refuse them. tests/test_tool_schemas.py shows it."""
        read = parse_tool_call_arguments('{"a": NaN, "b": -Infinity}')
        self.assertNotEqual(read["a"], read["a"])
        self.assertEqual(read["b"], float("-inf"))

    def test_nesting_that_a_person_could_write(self):
        raw = '{"a": ' + "[" * 200 + "]" * 200 + "}"
        self.assertEqual(parse_tool_call_arguments(raw), json.loads(raw))
        self.assertIn(RAW_ARGUMENTS_KEY, parse_tool_call_arguments(raw[:-1]))


class RepairTests(unittest.TestCase):
    def test_every_form(self):
        for case in load_cases("lenient", LenientCase):
            with self.subTest(case.why):
                self.assertNotEqual(case.read is None, case.error is None, "say one of them")
                kind = {"line": OneLine, "rows": SomeRows}[case.kind]
                if case.error is None:
                    self.assertEqual(kind(field=case.value).field, case.read)
                    continue
                with self.assertRaises(ValidationError) as caught:
                    kind(field=case.value)
                self.assertIn(case.error, str(caught.exception))
                self.assertEqual(caught.exception.errors()[0]["loc"][0], "field")

    def test_what_is_right_is_never_changed(self):
        for text in ("a", "- [ ] todo", "{x}", "1", "null", "true", '"quoted"', "a - b", "é👋"):
            with self.subTest(text):
                self.assertEqual(to_line(text), text)
                self.assertEqual(to_list([text]), [text])
                self.assertIs(type(to_list([text])[0]), str)
        rows = [{"a": 1}, ["b"], None, 5]
        self.assertIs(to_list(rows), rows)

    def test_a_repair_is_done_once_and_for_all(self):
        for case in load_cases("lenient", LenientCase):
            if case.error is None:
                kind = {"line": OneLine, "rows": SomeRows}[case.kind]
                with self.subTest(case.why):
                    self.assertEqual(kind(field=case.read).field, case.read)


class CommandTests(unittest.TestCase):
    def test_every_form(self):
        for case in load_cases("commands", CommandCase):
            with self.subTest(case.why):
                self.assertEqual(is_safe_command(case.command), case.safe)
                self.assertEqual(is_dangerous_command(case.command), case.dangerous)
                self.assertEqual(is_forbidden_command(case.command), case.forbidden)
                if case.check != "not said":
                    self.assertEqual(get_check_name(case.command), case.check)
                if case.parts is not None:
                    parts = [part for part, _ in split_command(case.command)]
                    self.assertEqual(parts, case.parts)

    def test_what_is_harmful_is_never_harmless(self):
        for case in load_cases("commands", CommandCase):
            # Not after a line break: that is a fault, see tests/test_faults.py.
            for before in ("", "ls && ", "ls; ", "ls | ", "ls & "):
                if case.dangerous:
                    with self.subTest(before + case.command):
                        self.assertFalse(is_safe_command(before + case.command))
                        self.assertTrue(is_dangerous_command(before + case.command))


class ExpectedOutputTests(unittest.TestCase):
    def test_only_what_nobody_sees_is_left_out(self):
        for printed, expected in {
            "a \r\nb\t\r\n": "a\nb",
            "  a\n\n b": "  a\n\n b",
            "a  b": "a  b",
            "a\n\n": "a\n",
            "": "",
            # Acceptable: these move to a new line on a screen as well.
            "a\x0cb\u2028c": "a\nb\nc",
        }.items():
            with self.subTest(printed):
                self.assertEqual(_simplify(printed), expected)


class PlaceTests(AgentTestCase):
    """The places in a plan, as they are written. More in tests/test_plan.py."""

    async def find(self, place: str) -> str:
        plan = {
            "goal": "g",
            "approach": "a",
            "findings": [{"fact": "f", "place": place}],
            "steps": [{"title": "s", "check": "c"}],
            "cases": [{"when": "w", "then": "t"}],
        }
        config = self.config(plan_mode=True)
        result = await self.invoke("present_plan", plan, config=config)
        return result.to_model_output()

    async def test_places(self):
        (self.cwd / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
        for place, problem in {
            "a.py:3": None,  # the empty line at the end
            "a.py:4": "only 3 lines",
            "a.py:1 - 2": None,
            "a.py:": None,
            "b.py": "There is no b.py",
            "a.py:1; lib/b.py:1": "There is no lib/b.py",
            "a.py#L1": "There is no a.py#L1",
            # Acceptable: a place helps the user to look. What is no number is taken for a
            # name in the file, and names are not checked here.
            "a.py:5-2": None,
            "a.py:1; b.py:1": None,
            "a.py:99:3": None,
        }.items():
            with self.subTest(place):
                shown = await self.find(place)
                if problem:
                    self.assertIn(problem, shown)
                else:
                    self.assertNotIn("There is no", shown)
                    self.assertNotIn("only", shown)


class CaseFileTests(unittest.TestCase):
    """A table that nobody reads, or a field with a wrong name, would test nothing."""

    def test_every_table_is_used(self):
        tests = "".join(f.read_text("utf-8") for f in CASES.parent.glob("test_*.py"))
        for file in CASES.iterdir():
            with self.subTest(file.name):
                self.assertEqual(file.suffix, ".json")
                self.assertIn(f'load_cases("{file.stem}"', tests)

    def test_a_table_with_a_mistake_fails(self):
        good = {"why": "w", "raw": "{}", "value": {}, "refused": False}
        for name, rows, message in (
            ("misspelled", [good, {**good, "why": "x", "valeu": {}}], "case 2: unknown ..valeu"),
            ("without a reason", [{**good, "why": " "}], "does not say why"),
            ("without a needed field", [{"why": "w"}], "raw"),
            ("a field that no case uses", [{"why": "w", "raw": ""}], "no case uses"),
            ("the same reason twice", [good, good], "twice"),
            ("no cases", [], "no cases"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                (Path(folder) / "t.json").write_text(json.dumps(rows), encoding="utf-8")
                with self.assertRaisesRegex(AssertionError, message):
                    load_cases("t", ArgumentCase, Path(folder))
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "t.json").write_text('[{"why": "w", "raw": "", "raw": "x"}]')
            with self.assertRaisesRegex(AssertionError, "twice"):
                load_cases("t", ArgumentCase, Path(folder))


if __name__ == "__main__":
    unittest.main()
