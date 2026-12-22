from pydantic import BaseModel, Field
from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolResult, ToolKind


class TestToolParams(BaseModel):
    message: str = Field(..., description="The message to echo back")


class TestTool(Tool):
    name = "test_tool"
    description = (
        "A test tool that echoes back the input message. "
        "This tool is discovered from .ai-agent/tools/test_tool.py"
    )
    kind = ToolKind.READ
    schema = TestToolParams

    def effects(self, params, cwd) -> Effects:
        return Effects()  # nothing. Without this method every call needs a question

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = TestToolParams(**invocation.params)
        message = params.message

        output = f"Test tool received: {message}\n"
        output += "Tool was discovered from: .ai-agent/tools/test_tool.py"

        return ToolResult.success_result(output)
