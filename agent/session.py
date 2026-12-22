from datetime import datetime
from typing import Any
import uuid
from agent.trace import Trace
from client.llm_client import LLMClient
from config.config import Config
from context.conversation import Conversation
from context.results import ResultStore
from hooks.hook_system import HookSystem
from prompts.system import get_system_prompt
from safety.approval import ApprovalManager
from tools.builtin.memory import load_user_memory
from tools.discovery import ToolDiscoveryManager
from tools.mcp.mcp_manager import MCPManager
from tools.registry import create_default_registry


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
            self.config.approval,
            self.config.cwd,
        )
        self.hook_system = HookSystem(config)
        self.session_id = str(uuid.uuid4())
        self.trace = Trace(config, self.session_id)
        self.created_at = datetime.now()
        self.updated_at = datetime.now()

        self.turn_count = 0

    async def initialize(self) -> None:
        await self.mcp_manager.initialize()
        self.mcp_manager.register_tools(self.tool_registry)

        self.discovery_manager.discover_all()
        prompt = get_system_prompt(
            self.config, self._load_memory(), self.tool_registry.get_tools()
        )
        results = ResultStore(self.config, self.session_id)
        self.conversation = Conversation(self.config, prompt, results)

    @property
    def open_todos(self) -> list[str]:
        return getattr(self.tool_registry.get("todos"), "open_items", [])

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
