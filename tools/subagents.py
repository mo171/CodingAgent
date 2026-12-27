import asyncio
from pathlib import Path
from typing import Any
from config.config import Config, MCPServerConfig
from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from dataclasses import dataclass
from pydantic import BaseModel, Field
from workspace.workspace import Workspace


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
    kind = ToolKind.OTHER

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

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        # Its tools ask for themselves, so it must not run next to others.
        return Effects(alone=True)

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
        from agent.outcome import Outcome, Status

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
        subagent_config.final_check = False  # the whole work is checked, not each part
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
        last_text = ""
        outcome: Outcome | None = None
        child: Workspace | None = None

        async def run_agent() -> None:
            nonlocal last_text, outcome, child

            async with Agent(
                subagent_config,
                confirmation_callback=invocation.confirmation_callback,
            ) as agent:
                child = agent.session.tool_registry.workspace
                if invocation.workspace:
                    invocation.workspace.share_history(child)
                async for event in agent.run(prompt):
                    if event.type == AgentEventType.TOOL_CALL_START:
                        tool_calls.append(event.data.get("name"))
                    elif event.type == AgentEventType.TEXT_COMPLETE:
                        last_text = event.data.get("content")
                    elif event.type == AgentEventType.AGENT_END:
                        outcome = event.data.get("outcome")

        try:
            # Also stops a model call or tool that never returns.
            await asyncio.wait_for(run_agent(), self.definition.timeout_seconds)
        except asyncio.TimeoutError:
            seconds = f"{self.definition.timeout_seconds:g}"
            outcome = Outcome(Status.STOPPED, f"timed out after {seconds} seconds")
        except Exception as e:
            outcome = Outcome(Status.FAILED, f"{type(e).__name__}: {e}")
        # Also if it did not come to an end: what it changed is changed.
        if child and invocation.workspace:
            invocation.workspace.adopt(child)
        if outcome is None:
            outcome = Outcome(Status.FAILED, "it ended without an outcome")

        name = self.definition.name
        called = f"Tools called: {', '.join(tool_calls) or 'None'}"
        if outcome.completed:
            if outcome.checks:
                called += f"\n{outcome.checks}"
            return ToolResult.success_result(
                f"Sub-agent '{name}' completed. {called}\n\nResult:\n{outcome.answer}"
            )
        # What it found so far may help, but it is not an answer.
        return ToolResult.error_result(
            f"Sub-agent '{name}' {outcome.status.value}: {outcome.reason}",
            output=f"{called}\n\nLast words:\n{last_text or 'None'}",
        )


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
    allowed_tools=["read_file", "grep", "list_dir", "code_outline"],
    max_turns=10,
    timeout_seconds=300,
)

# Not a tool of the model: the user asks for it when a plan is shown.
PLAN_REVIEWER = SubagentDefinition(
    name="plan_reviewer",
    description="Looks for gaps in a plan",
    goal_prompt="""You review a plan before anybody builds it. You did not write it.
Compare it with the request of the user, word for word, and with the code.
Look for: a part of the request that no step does, a case that would come out wrong, code
that uses what is changed and is forgotten, a step that cannot work as described, a choice
left open, a much simpler way that the code already offers.
Open the files before you claim something. Do NOT modify any files.
Answer with at most five points, the worst first, each with path:line and what to change.
No praise and no matters of taste. If the plan is sound, say only that.""",
    allowed_tools=["read_file", "grep", "glob", "list_dir", "code_outline"],
    max_turns=25,
    timeout_seconds=400,
)


def get_default_subagent_definitions() -> list[SubagentDefinition]:
    return [
        CODEBASE_INVESTIGATOR,
        CODE_REVIEWER,
    ]
