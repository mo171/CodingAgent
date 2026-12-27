from datetime import datetime
from typing import Any
import uuid
from agent.plan import Plan, PlannedWork
from agent.trace import Trace
from client.llm_client import LLMClient
from config.config import Config
from context.conversation import Conversation
from context.results import ResultStore
from hooks.hook_system import HookSystem
from prompts.system import PLAN_MODE, get_system_prompt
from safety.approval import ApprovalManager
from tools.builtin import PresentPlanTool
from tools.builtin.memory import load_user_memory
from tools.discovery import ToolDiscoveryManager
from tools.mcp.mcp_manager import MCPManager
from tools.registry import create_default_registry
from workspace.checks import find_checks


class Session:
    def __init__(self, config: Config):
        self.config = config
        self.client = LLMClient(config=config)
        self.tool_registry = create_default_registry(config)
        self.conversation: Conversation | None = None
        self.discovery_manager = ToolDiscoveryManager(
            self.config,
            self.tool_registry,
        )
        self.mcp_manager = MCPManager(self.config)
        self.approval_manager = ApprovalManager(
            self.config,
            scratch=self.tool_registry.workspace.scratch,
        )
        self.hook_system = HookSystem(config)
        self.session_id = str(uuid.uuid4())
        self.trace = Trace(config, self.session_id)
        self.created_at = datetime.now()
        self.updated_at = datetime.now()

        self.turn_count = 0
        self.work: PlannedWork | None = None
        self._checks: list[str] | None = None

    async def initialize(self) -> None:
        self.tool_registry.workspace.open()
        await self.mcp_manager.initialize()
        self.mcp_manager.register_tools(self.tool_registry)

        self.discovery_manager.discover_all()
        self._prompt = get_system_prompt(
            self.config,
            self._load_memory(),
            self.tool_registry.get_tools(),
            self.checks,
            self.tool_registry.workspace.scratch,
        )
        results = ResultStore(self.config, self.session_id)
        self.conversation = Conversation(self.config, self._prompt, results)

    @property
    def checks(self) -> list[str]:
        """How this project is tested. What the user wrote down wins over a guess."""
        if self.config.checks is not None:
            return self.config.checks
        if self._checks is None:
            self._checks = find_checks(self.tool_registry.workspace.root)
        return self._checks

    @property
    def open_todos(self) -> list[str]:
        return getattr(self.tool_registry.get("todos"), "open_items", [])

    @property
    def plan(self) -> Plan | None:
        """The plan that is being carried out."""
        return self.work.plan if self.work else None

    @property
    def plan_is_missing(self) -> bool:
        return self._can_plan and self._plan_tool.last is None

    @property
    def last_plan(self) -> Plan | None:
        return self._plan_tool.last

    @property
    def _plan_tool(self) -> PresentPlanTool:
        return self.tool_registry.get(PresentPlanTool.name)

    @property
    def _can_plan(self) -> bool:
        """Not a sub-agent of the planner: it may only look, but has nothing to present."""
        return self._plan_tool in self.tool_registry.get_tools()

    def switch_plan_mode(self, on: bool) -> None:
        self.config.plan_mode = on
        self._plan_tool.forget()

    def start_work(self, plan: Plan) -> None:
        """The user said yes."""
        self.switch_plan_mode(False)
        self.work = PlannedWork(plan, len(self.tool_registry.workspace.facts))
        if todos := self.tool_registry.get("todos"):
            todos.set_items([step.title for step in plan.steps])

    def finish_work(self) -> None:
        """A run was completed. The plan is done, unless something is left of it."""
        if self.work and not self.open_todos:
            self.work = None

    async def clear(self) -> None:
        """A fresh start, in the same mode."""
        # The next conversation would not know of them.
        await self.tool_registry.workspace.background.stop_all()
        self.conversation.clear()
        self.work = None
        self._plan_tool.forget()
        if todos := self.tool_registry.get("todos"):
            todos.set_items([])
        self.tool_registry.workspace.requests.clear()

    def update_prompt(self) -> None:
        """The mode can change in the middle of a run."""
        extra = f"\n\n{PLAN_MODE}" if self._can_plan else ""
        self.conversation.system_prompt = self._prompt + extra

    def _load_memory(self) -> str | None:
        try:
            entries = load_user_memory(self.config)["entries"]
        except OSError:
            return None

        if not entries:
            return None

        lines = ["User preferences and notes:"]
        for key, value in entries.items():
            lines.append(f"- {key}: {value}")

        return "\n".join(lines)

    def increment_turn(self) -> int:
        self.turn_count += 1
        self.updated_at = datetime.now()

        return self.turn_count

    def get_stats(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "created_at": self.created_at.isoformat(),
            "turn_count": self.turn_count,
            "message_count": self.conversation.message_count,
            "token_usage": self.conversation.total_usage,
            "tools_count": len(self.tool_registry.get_tools()),
            "mcp_servers": self.mcp_manager.connected_count,
        }
