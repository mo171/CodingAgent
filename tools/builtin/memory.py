from pathlib import Path
from typing import Any
import json
import locale
from config.config import Config
from config.loader import get_data_dir
from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from pydantic import BaseModel, Field


MEMORY_FILE_NAME = "user_memory.json"


def load_user_memory(config: Config) -> dict:
    """Read the saved memory. Also used to put it into the system prompt."""
    data_dir = get_data_dir(config)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / MEMORY_FILE_NAME

    if not path.exists():
        return {"entries": {}}

    raw = path.read_bytes()
    # Older versions wrote this file in the encoding of the operating system.
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        try:
            memory = json.loads(raw.decode(encoding))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(memory, dict) and isinstance(memory.get("entries"), dict):
            return memory

    # Unreadable: move it aside, so that the next save cannot destroy it.
    if raw.strip():
        path.replace(path.with_suffix(".damaged.json"))
    return {"entries": {}}


class MemoryParams(BaseModel):
    action: str = Field(
        ..., description="Action: 'set', 'get', 'delete', 'list', 'clear'"
    )
    key: str | None = Field(
        None, description="Memory key (required for `set`, `get`, `delete`)"
    )
    value: str | None = Field(None, description="Value to store (required for `set`)")


class MemoryTool(Tool):
    name = "memory"
    description = "Store and retrieve persistent memory. Use this to remember user preferences, important context or notes."
    kind = ToolKind.MEMORY
    schema = MemoryParams

    def _load_memory(self) -> dict:
        return load_user_memory(self.config)

    def _save_memory(self, memory: dict) -> None:
        data_dir = get_data_dir(self.config)
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / MEMORY_FILE_NAME

        # Write to a second file and swap. If writing fails, the old one is intact.
        temporary_path = path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(memory, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        temporary_path.replace(path)

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(alone=True)  # only the agent's own data

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = MemoryParams(**invocation.params)
        action = params.action.lower()

        if action == "set":
            if not params.key or not params.value:
                return ToolResult.error_result(
                    "`key` and `value` are required for 'set' action"
                )
            memory = self._load_memory()
            memory["entries"][params.key] = params.value
            self._save_memory(memory)

            return ToolResult.success_result(f"Set memory: {params.key}")
        elif action == "get":
            if not params.key:
                return ToolResult.error_result("`key` required for 'get' action")

            memory = self._load_memory()
            if params.key not in memory.get("entries", {}):
                return ToolResult.success_result(
                    f"Memory not found: {params.key}",
                    metadata={
                        "found": False,
                    },
                )
            return ToolResult.success_result(
                f"Memory found: {params.key}: {memory['entries'][params.key]}",
                metadata={
                    "found": True,
                },
            )
        elif action == "delete":
            if not params.key:
                return ToolResult.error_result("`key` required for 'delete' action")
            memory = self._load_memory()
            if params.key not in memory.get("entries", {}):
                return ToolResult.success_result(f"Memory not found: {params.key}")

            del memory["entries"][params.key]
            self._save_memory(memory)

            return ToolResult.success_result(f"Deleted memory: {params.key}")
        elif action == "list":
            memory = self._load_memory()
            entries = memory.get("entries", {})
            if not entries:
                return ToolResult.success_result(
                    f"No memories stored",
                    metadata={
                        "found": False,
                    },
                )
            lines = [f"Stored memories:"]
            for key, value in sorted(entries.items()):
                lines.append(f"  {key}: {value}")

            return ToolResult.success_result(
                "\n".join(lines),
                metadata={
                    "found": True,
                },
            )
        elif action == "clear":
            memory = self._load_memory()
            count = len(memory.get("entries", {}))
            memory["entries"] = {}
            self._save_memory(memory)
            return ToolResult.success_result(f"Cleared {count} memory entries")
        else:
            return ToolResult.error_result(f"Unknown action: {params.action}")
