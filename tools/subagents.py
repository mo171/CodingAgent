import asyncio
from typing import Any
from config.config import Config, MCPServerConfig
from tools.base import Tool, ToolInvocation, ToolResult
from dataclasses import dataclass
from pydantic import BaseModel, Field


class SubagentParams(BaseModel):
    goal: str = Field(
        ..., description="The specific task or goal for the subagent to accomplish"
    )


@dataclass
class SubagentDefinition:
    name: str
    description: str
    goal_prompt: str
    allowed_tools: list[str] | None = None
    max_turns: int = 20
    timeout_seconds: float = 600


class SubagentTool(Tool):
    def __init__(self, config: Config, definition: SubagentDefinition):
        super().__init__(config)
        self.definition = definition

    @property
    def name(self) -> str:
        return f"subagent_{self.definition.name}"

    @property
    def description(self) -> str:
        return self.definition.description

    schema = SubagentParams

    def is_mutating(self, params: dict[str, Any]) -> bool:
        return True

    def _get_allowed_tools(self) -> list[str] | None:
        """A sub-agent may never use a tool that its parent may not use."""
        own_tools = self.definition.allowed_tools
        parent_tools = self.config.allowed_tools

        if not own_tools:
            return parent_tools
        if not parent_tools:
            return own_tools

        return [name for name in own_tools if name in parent_tools]

    def _get_mcp_servers(
        self, allowed_tools: list[str] | None
    ) -> dict[str, MCPServerConfig]:
        """Starting a server takes time, so leave out those it may not use."""
        servers = self.config.mcp_servers
        if allowed_tools is None:
            return servers

        return {
            name: server
            for name, server in servers.items()
            if any(tool.startswith(f"{name}__") for tool in allowed_tools)
        }

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        from agent.agent import Agent
        from agent.events import AgentEventType

        params = SubagentParams(**invocation.params)
        if not params.goal:
            return ToolResult.error_result("No goal specified for sub-agent")

        allowed_tools = self._get_allowed_tools()
        if allowed_tools is not None and not allowed_tools:
            return ToolResult.error_result(
                f"Sub-agent '{self.definition.name}' has no tools left, because "
                "allowed_tools in the configuration excludes all of them"
            )

        subagent_config = self.config.model_copy(deep=True)
        subagent_config.max_turns = self.definition.max_turns
        subagent_config.allowed_tools = allowed_tools
        subagent_config.mcp_servers = self._get_mcp_servers(allowed_tools)

        prompt = f"""You are a specialized sub-agent with a specific task to complete.

        {self.definition.goal_prompt}

        YOUR TASK:
        {params.goal}

        IMPORTANT:
        - Focus only on completing the specified task
        - Do not engage in unrelated actions
        - Once you have completed the task or have the answer, provide your final response
        - Be concise and direct in your output
        """

        tool_calls = []
        final_response = None
        error = None
        terminate_response = "goal"

        async def run_agent() -> None:
            nonlocal final_response, error, terminate_response

            async with Agent(
                subagent_config,
                confirmation_callback=invocation.confirmation_callback,
            ) as agent:
                async for event in agent.run(prompt):
                    if event.type == AgentEventType.TOOL_CALL_START:
                        tool_calls.append(event.data.get("name"))
                    elif event.type == AgentEventType.TEXT_COMPLETE:
                        final_response = event.data.get("content")
                    elif event.type == AgentEventType.AGENT_END:
                        if final_response is None:
                            final_response = event.data.get("response")
                    elif event.type == AgentEventType.AGENT_ERROR:
                        terminate_response = "error"
                        error = event.data.get("error", "Unknown")
                        final_response = f"Sub-agent error: {error}"

        try:
            # Also stops a model call or tool that never returns.
            await asyncio.wait_for(run_agent(), self.definition.timeout_seconds)
        except asyncio.TimeoutError:
            terminate_response = "timeout"
            final_response = "Sub-agent timed out"
        except Exception as e:
            terminate_response = "error"
            error = str(e)
            final_response = f"Sub-agent failed: {e}"

        result = f"""Sub-agent '{self.definition.name}' completed. 
        Termination: {terminate_response}
        Tools called: {', '.join(tool_calls) if tool_calls else 'None'}

        Result:
        {final_response or 'No response'}
        """

        if error:
            return ToolResult.error_result(result)

        return ToolResult.success_result(result)


CODEBASE_INVESTIGATOR = SubagentDefinition(
    name="codebase_investigator",
    description="Investigates the codebase to answer questions about code structure, patterns, and implementations",
    goal_prompt="""You are a codebase investigation specialist.
Your job is to explore and understand code to answer questions.
Use grep with several likely words at once, glob and code_outline to find the right code.
Then read only the functions that matter, with read_file and symbol.
Name files with line numbers in your answer.
Do NOT modify any files.""",
    allowed_tools=[
        "read_file",
        "grep",
        "glob",
        "list_dir",
        "search_code",
        "code_outline",
    ],
)

CODE_REVIEWER = SubagentDefinition(
    name="code_reviewer",
    description="Reviews code changes and provides feedback on quality, bugs, and improvements",
    goal_prompt="""You are a code review specialist.
Your job is to review code and provide constructive feedback.
Look for bugs, code smells, security issues, and improvement opportunities.
Use grep, code_outline and list_dir to find the code, and read_file to examine it.
Grep the name of a changed function to see what else uses it.
Do NOT modify any files.""",
    allowed_tools=["read_file", "grep", "list_dir", "search_code", "code_outline"],
    max_turns=10,
    timeout_seconds=300,
)


def get_default_subagent_definitions() -> list[SubagentDefinition]:
    return [
        CODEBASE_INVESTIGATOR,
        CODE_REVIEWER,
    ]
