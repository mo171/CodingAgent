from pathlib import Path
from typing import Any, Literal
from config.config import Config
from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from pydantic import BaseModel, Field

MARKS = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}


class TodoItem(BaseModel):
    content: str = Field(..., min_length=1, description="What is to be done")
    status: Literal["pending", "in_progress", "completed"] = "pending"


class TodosParams(BaseModel):
    items: list[TodoItem] = Field(
        ...,
        description="The whole list in its order, also what is already completed. It "
        "replaces the list before. Empty to remove it",
    )


class TodosTool(Tool):
    name = "todos"
    description = (
        "Keep the plan for a task with several steps. Send the whole list each time "
        "something changes, with one item in_progress. Open items are shown to you "
        "again before you finish."
    )
    kind = ToolKind.MEMORY
    schema = TodosParams

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        self._items: list[TodoItem] = []

    @property
    def open_items(self) -> list[str]:
        return [item.content for item in self._items if item.status != "completed"]

    def set_items(self, items: list[str]) -> None:
        self._items = [TodoItem(content=item) for item in items]

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(alone=True)  # only the agent's own data

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        self._items = TodosParams(**invocation.params).items
        lines = [f"{MARKS[item.status]} {item.content}" for item in self._items]
        return ToolResult.success_result("\n".join(lines) or "The list is empty")
