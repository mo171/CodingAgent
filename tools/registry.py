from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from client.response import RAW_ARGUMENTS_KEY
from config.config import Config
from hooks.hook_system import HookSystem
from safety.approval import ApprovalManager, Verdict
from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolResult
import logging
from tools.builtin import CodeOutlineTool, PresentPlanTool, get_all_builtin_tools
from tools.subagents import SubagentTool, get_default_subagent_definitions
from workspace.workspace import Changed, Workspace

logger = logging.getLogger(__name__)


class ToolRegistry:
    def __init__(self, config: Config):
        self._tools: dict[str, Tool] = {}
        self._mcp_tools: dict[str, Tool] = {}
        self.config = config
        self.workspace = Workspace(config)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            logger.warning(f"Overwriting existing tool: {tool.name}")

        self._tools[tool.name] = tool
        logger.debug(f"Registered tool: {tool.name}")

    def register_mcp_tool(self, tool: Tool) -> None:
        self._mcp_tools[tool.name] = tool
        logger.debug(f"Registered MCP tool: {tool.name}")

    def unregister(self, name: str) -> bool:
        if name in self._tools:
            del self._tools[name]
            return True

        return False

    def get(self, name: str) -> Tool | None:
        if name in self._tools:
            return self._tools[name]
        elif name in self._mcp_tools:
            return self._mcp_tools[name]

        return None

    def get_tools(self) -> list[Tool]:
        tools: list[Tool] = []

        for tool in self._tools.values():
            tools.append(tool)

        for mcp_tool in self._mcp_tools.values():
            tools.append(mcp_tool)

        return [tool for tool in tools if self._is_allowed(tool.name)]

    def _is_allowed(self, name: str) -> bool:
        if name == PresentPlanTool.name and not self.config.plan_mode:
            return False
        return not self.config.allowed_tools or name in self.config.allowed_tools

    def get_schemas(self) -> list[dict[str, Any]]:
        return [tool.to_openai_schema() for tool in self.get_tools()]

    def runs_together(self, name: str, params: dict[str, Any], cwd: Path) -> bool:
        """May this call overlap with its neighbours? Only if it certainly just reads."""
        effects = self._get_effects(name, params, cwd)
        return effects is not None and effects.only_reads

    def may_change(self, name: str, params: dict[str, Any], cwd: Path) -> bool:
        """Also true if nobody knows."""
        effects = self._get_effects(name, params, cwd)
        return effects is None or effects.may_change

    def _get_effects(
        self, name: str, params: dict[str, Any], cwd: Path
    ) -> Effects | None:
        """None if the call is wrong and will be refused."""
        tool = self.get(name)
        if tool is None or RAW_ARGUMENTS_KEY in params or tool.validate_params(params):
            return None
        try:
            return tool.effects(params, cwd)
        except Exception as e:
            logger.warning(f"{name} cannot say what it does: {e}")
            return None

    async def invoke(
        self,
        name: str,
        params: dict[str, Any],
        cwd: Path,
        hook_system: HookSystem,
        approval_manager: ApprovalManager | None,
    ) -> ToolResult:
        prepared = await self.prepare(name, params, cwd, hook_system, approval_manager)
        return await self.run(prepared)

    async def prepare(
        self,
        name: str,
        params: dict[str, Any],
        cwd: Path,
        hook_system: HookSystem,
        approval_manager: ApprovalManager | None,
    ) -> PreparedCall:
        """Everything before the tool runs. Every call passes here, in this order:
        does it exist, are the arguments right, hooks, permission. Without an approval
        manager nothing is checked: only for tests of a single tool."""
        call = PreparedCall(name, params, hook_system)
        tool = self.get(name)
        # Hiding a tool from the model is not enough: it could still ask for it.
        if tool is None or not self._is_allowed(name):
            return call.refuse(f"Unknown tool: {name}")

        if RAW_ARGUMENTS_KEY in params:
            raw = str(params[RAW_ARGUMENTS_KEY])[:200]
            errors = [f"Arguments must be a JSON object, got: {raw}"]
        else:
            errors = tool.validate_params(params)
        if errors:
            return call.refuse(f"Invalid parameters: {'; '.join(errors)}")

        if reason := await hook_system.trigger_before_tool(name, params):
            return call.refuse(reason)

        call.tool = tool
        call.invocation = ToolInvocation(
            params=params,
            cwd=cwd,
            workspace=self.workspace,
            confirmation_callback=(
                approval_manager.confirmation_callback if approval_manager else None
            ),
            ask_user=(
                approval_manager.ask_user
                if approval_manager and approval_manager.question_callback
                else None
            ),
        )
        if approval_manager:
            try:
                refusal = await self._ask_permission(call, approval_manager)
            except Exception as e:
                # For example an edit that does not fit. Nobody is asked about it.
                return call.refuse(str(e) or f"Cannot prepare {name}: {type(e).__name__}")
            if refusal:
                return call.refuse(refusal)
        return call

    async def _ask_permission(
        self, call: PreparedCall, manager: ApprovalManager
    ) -> str | None:
        """Returns why the call may not run, or None if it may."""
        effects = call.tool.effects(call.params, call.invocation.cwd)
        decision = manager.authorize(effects)
        if decision.verdict is Verdict.ALLOW:
            return None
        if decision.verdict is Verdict.DENY:
            return (
                f"Operation rejected by safety policy: {decision.reason}. "
                f"{decision.advice or 'Do not try to reach the same in another way'}"
            )

        if manager.was_refused(call.name, call.params):
            return (
                f"The user already rejected exactly this ({decision.reason}), so nobody "
                f"was asked again. {decision.advice}"
            )
        confirmation = await call.tool.get_confirmation(call.invocation)
        confirmation.description += f"\n({decision.reason})"
        if manager.request_confirmation(confirmation):
            return None
        return (
            f"User rejected the operation ({decision.reason}). It was not run. "
            f"{decision.advice}"
        )

    async def run(self, call: PreparedCall) -> ToolResult:
        result = call.refusal
        planning, facts = self.config.plan_mode, len(self.workspace.facts)
        if result is None:
            try:
                effects = call.tool.effects(call.params, call.invocation.cwd)
                work = call.tool.execute(call.invocation)
                if effects.unknown or effects.opaque:
                    result, _ = await self.workspace.watch(work)
                else:
                    result = await self.workspace.watch_files(effects.writes, work)
            except Exception as e:
                logger.exception(f"Tool {call.name} raised unexpected error")
                result = ToolResult.error_result(
                    f"Internal error: {str(e)}",
                    metadata={"tool_name": call.name},
                )

        if planning:
            result.notes += self._report_changes(facts)
        if path := result.metadata.get("path"):
            result.notes += self.workspace.get_new_instructions(Path(path))

        result.notes += await call.hooks.trigger_after_tool(call.name, call.params, result)
        return result

    def _report_changes(self, start: int) -> list[str]:
        """The user may allow a command that nobody can judge. Then this tells the truth."""
        facts = self.workspace.facts[start:]
        files = [file for f in facts if isinstance(f, Changed) for file in f.files]
        if not files:
            return []
        return [
            f"[Harness] This changed {', '.join(files[:10])}, although you are only planning. "
            "Tell the user, and that /undo takes it back."
        ]


@dataclass
class PreparedCall:
    """A call that passed every check, or the reason why it did not."""

    name: str
    params: dict[str, Any]
    hooks: HookSystem
    tool: Tool | None = None
    invocation: ToolInvocation | None = None
    refusal: ToolResult | None = None

    def refuse(self, reason: str) -> PreparedCall:
        self.refusal = ToolResult.error_result(
            reason, metadata={"tool_name": self.name}
        )
        return self


def create_default_registry(config: Config) -> ToolRegistry:
    registry = ToolRegistry(config)

    for tool_class in get_all_builtin_tools():
        if tool_class is CodeOutlineTool and not config.code_index.enabled:
            continue
        registry.register(tool_class(config))

    for subagent_def in get_default_subagent_definitions():
        registry.register(SubagentTool(config, subagent_def))

    return registry
