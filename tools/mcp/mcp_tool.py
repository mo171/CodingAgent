from pathlib import Path
from typing import Any
from config.config import Config
from safety.effects import UNKNOWN, Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from tools.mcp.client import MCPClient, MCPToolInfo


class MCPTool(Tool):

    def __init__(
        self,
        config: Config,
        client: MCPClient,
        tool_info: MCPToolInfo,
        name: str,
    ) -> None:
        super().__init__(config)
        self._tool_info = tool_info
        self._client = client
        self.name = name
        self.description = self._tool_info.description

    @property
    def schema(self) -> dict[str, Any]:
        input_schema = self._tool_info.input_schema or {}
        schema = {
            "type": "object",
            "properties": input_schema.get("properties", {}),
            "required": input_schema.get("required", []),
        }
        # Nested types are described here and referenced from "properties".
        if "$defs" in input_schema:
            schema["$defs"] = input_schema["$defs"]

        return schema

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        if self._client.config.trusted:
            return Effects(network=True, alone=True, opaque=True)
        # The server itself says that this tool changes nothing.
        if self._tool_info.read_only:
            return Effects(network=True)
        return UNKNOWN

    kind = ToolKind.MCP

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        try:
            result = await self._client.call_tool(
                self._tool_info.name,
                invocation.params,
            )
            output = result.get("output", "")
            is_error = result.get("is_error", False)

            if is_error:
                return ToolResult.error_result(output)

            return ToolResult.success_result(output)
        except Exception as e:
            return ToolResult.error_result(f"MCP tool failed: {e}")
