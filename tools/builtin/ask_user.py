from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, Field, StringConstraints

from safety.effects import Effects
from tools.base import Question, Tool, ToolInvocation, ToolKind, ToolResult

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

DECIDE = (
    "Decide yourself what fits the request best, go on, and say in your final answer "
    "what you assumed."
)


class AskUserParams(BaseModel):
    question: Text = Field(..., description="One question that can be understood alone")
    options: list[Text] = Field(
        default_factory=list,
        max_length=4,
        description="Up to four likely answers, the one you would choose first. The user "
        "can also write something else",
    )


class AskUserTool(Tool):
    name = "ask_user"
    description = (
        "Ask the user one question, get the answer and go on working. Use it instead of a "
        "question in your reply, which would end your work. Only if the user wants to be "
        "asked, or if the request can mean things that lead to different work and neither "
        "the files nor earlier answers settle it. Otherwise decide yourself and say what "
        "you assumed. Not for permission: what needs one is shown to the user anyway."
    )
    kind = ToolKind.OTHER
    schema = AskUserParams

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(alone=True)

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = AskUserParams(**invocation.params)
        if invocation.ask_user is None:
            return ToolResult.error_result(f"Nobody can answer here. {DECIDE}")

        answer = invocation.ask_user(Question(params.question, tuple(params.options)))
        if answer is None:
            return ToolResult.success_result(f"The user gave no answer. {DECIDE}")
        return ToolResult.success_result(f"The user answered: {answer}", from_user=True)
