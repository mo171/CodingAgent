"""The tools with which somebody else tries the work, see agent/check.py.

What counts is what a command really printed and how it ended, never what the model says. The
model has to write down before what must come out, and the harness compares. A command that
only prints something always ends well, also if the result is wrong.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import tempfile
from typing import Any
import uuid

from pydantic import BaseModel, Field

from config.config import Config
from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from tools.builtin.shell import ShellParams, ShellTool
from utils.lenient import Line, Rows
from workspace.workspace import Ran

MAX_NAME_CHARS = 200
FAILED = (
    "[Harness] The case {name!r} does not hold. {ending}. If your command is wrong, correct it and send "
    "it again with the same `case`. If the work is wrong, leave it so and go on."
)


@dataclass
class Case:
    name: str  # in the words of the request
    params: dict[str, Any]
    exit_code: int | None = None  # None: it did not end in time
    output: str = ""
    missing: list[str] = field(default_factory=list)  # expected, but not printed
    tried: bool = True  # False: it could not be tried again

    @property
    def holds(self) -> bool:
        return self.tried and self.exit_code == 0 and not self.missing

    @property
    def fails(self) -> bool:
        return self.tried and not self.holds

    @property
    def ending(self) -> str:
        if self.exit_code is None:
            return "It did not end in time"
        if self.exit_code:
            return f"Exit code {self.exit_code}"
        return f"The output does not contain {', '.join(map(repr, self.missing))}"


def _simplify(text: str) -> str:
    """Without what nobody sees: the kind of line end, and spaces before it."""
    return "\n".join(line.rstrip() for line in text.splitlines())


class CaseList:
    def __init__(self) -> None:
        self.cases: dict[str, Case] = {}
        self.withdrawn: dict[str, str] = {}  # name -> the reason
        self.nowhere = str(Path(tempfile.gettempdir()) / f"no-cache-{uuid.uuid4().hex}")


class CaseParams(ShellParams):
    case: Line | None = Field(
        None,
        description="If this command decides a case: what the request says, in its words. "
        "The same words again replace the case",
    )
    expect: Rows[Line] = Field(
        default_factory=list,
        description="Needed with `case`: texts that must be in the output if the work is "
        "right, exactly as they are printed. Take them from the request, not from a run",
    )


class CaseShellTool(ShellTool):
    """The normal shell, with the same name, so that every rule and hook for it counts."""

    schema = CaseParams

    def __init__(self, config: Config, found: CaseList):
        super().__init__(config)
        self._found = found

    def _build_environment(self) -> dict[str, str]:
        """Python must not run a compiled file of the code before the fix. It takes one for
        right if time and size are the same. Here it looks into a folder that stays empty."""
        empty = self._found.nowhere
        return super()._build_environment() | {
            "PYTHONPYCACHEPREFIX": empty,
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = CaseParams(**invocation.params)
        if params.case and (len(params.case) > MAX_NAME_CHARS or ";" in params.case):
            return ToolResult.error_result(
                "One thing for each case, in a short sentence. Nothing was run. Send a command "
                "of its own for each of them, then one sees which of them fails"
            )
        if params.case and not params.expect:
            return ToolResult.error_result(
                "Nothing was run. Say in `expect` what must be printed if the work is right"
            )
        if params.case and params.background:
            return ToolResult.error_result("A case has to end, so not in the background")
        facts = invocation.workspace.facts
        before = len(facts)
        result = await super().execute(invocation)
        if params.case is None or not any(isinstance(f, Ran) for f in facts[before:]):
            return result
        printed = _simplify(result.full_output or result.output)
        case = Case(params.case, invocation.params, result.exit_code, result.output)
        case.missing = [text for text in params.expect if _simplify(text) not in printed]
        self._found.cases[case.name] = case
        self._found.withdrawn.pop(case.name, None)
        if case.fails:
            result.notes.append(FAILED.format(name=case.name, ending=case.ending))
        return result


class WithdrawParams(BaseModel):
    case: Line
    because: Line = Field(..., description="Why the request does not ask for it")


class WithdrawCaseTool(Tool):
    name = "withdraw_case"
    description = "Take back a case that the request does not ask for. The user sees the reason."
    kind = ToolKind.OTHER
    schema = WithdrawParams

    def __init__(self, config: Config, found: CaseList):
        super().__init__(config)
        self._found = found

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(alone=True)

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = WithdrawParams(**invocation.params)
        if params.case not in self._found.cases:
            there = "; ".join(self._found.cases) or "none"
            return ToolResult.error_result(f"There is no such case. There are: {there}")
        del self._found.cases[params.case]
        self._found.withdrawn[params.case] = params.because
        return ToolResult.success_result("Withdrawn")
