from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from tools.builtin.shell import show_news


class BackgroundParams(BaseModel):
    id: str = Field(..., description="What `shell` returned, such as bg1")
    wait_for: str | None = Field(
        None, min_length=1, description="Come back as soon as this text was printed"
    )
    timeout: float = Field(
        10, ge=0, le=600, description="The most seconds to wait for something new"
    )
    stop: bool = Field(False, description="End it, and everything it started")


class BackgroundTool(Tool):
    name = "background"
    description = (
        "Read what a command started with `background` in `shell` has printed since you "
        "last looked, or stop it. You hear by yourself when one ends."
    )
    kind = ToolKind.SHELL
    schema = BackgroundParams

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(alone=True)  # only what the user allowed to start

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = BackgroundParams(**invocation.params)
        try:
            if params.stop:
                news, changes = await invocation.workspace.stop(params.id)
            else:
                news, changes = await invocation.workspace.look(
                    params.id, params.wait_for, params.timeout
                )
        except ValueError as e:
            return ToolResult.error_result(str(e))
        return show_news(news, changes, params.wait_for)
