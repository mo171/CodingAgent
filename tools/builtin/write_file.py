from pathlib import Path
from typing import Any
from safety.effects import Effects
from tools.base import (
    FileDiff,
    Tool,
    ToolConfirmation,
    ToolInvocation,
    ToolKind,
    ToolResult,
)
from pydantic import BaseModel, Field

from tools.search.usages import describe_usages
from utils.paths import resolve_path
from workspace.workspace import Text, Unseen


class WriteFileParams(BaseModel):
    path: str = Field(
        ...,
        description="Path to the file to write (relative to working directory or absolute)",
    )
    content: str = Field(..., description="Content to write to the file")
    create_directories: bool = Field(
        True, description="Create parent directories if they don't exist"
    )


class CannotWrite(Exception):
    pass


class WriteFileTool(Tool):
    name = "write_file"
    description = (
        "Write content to a file. Creates the file if it doesn't exist, "
        "or overwrites if it does, which needs that you have read all of it. Parent directories are created automatically. "
        "Use this for creating new files or completely replacing file contents. "
        "For partial modifications, use the edit tool instead."
    )
    kind = ToolKind.WRITE
    schema = WriteFileParams

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        path = resolve_path(cwd, params["path"])
        return Effects(writes=(path,), replaces=path.exists())

    async def get_confirmation(self, invocation: ToolInvocation) -> ToolConfirmation:
        path, before, diff = self._prepare(invocation)
        action = "Created" if before is None else "Updated"
        return ToolConfirmation(
            tool_name=self.name,
            params=invocation.params,
            description=f"{action} file: {path}",
            diff=diff,
        )

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        workspace = invocation.workspace
        try:
            path, before, diff = self._prepare(invocation)
            workspace.write(path, diff.new_content, like=before)
        except (CannotWrite, OSError, ValueError) as e:
            return ToolResult.error_result(str(e))

        content = diff.new_content
        problem = workspace.describe_error(
            path, before.content if before else None, content
        )
        action = "Created" if before is None else "Updated"
        lines = len(content.splitlines())
        usages = await describe_usages(
            invocation.cwd, path, diff.old_content, content
        )
        return ToolResult.success_result(
            f"{action} {path} {lines} lines{usages}",
            diff=diff,
            notes=[problem] if problem else [],
            metadata={
                "path": str(path),
                "is_new_file": before is None,
                "lines": lines,
                "bytes": len(content.encode("utf-8")),
            },
        )

    def _prepare(self, invocation: ToolInvocation) -> tuple[Path, Text | None, FileDiff]:
        params = WriteFileParams(**invocation.params)
        path = resolve_path(invocation.cwd, params.path)

        before = None
        if path.exists():
            try:
                before = invocation.workspace.read(path)
                invocation.workspace.require_seen(path, before, complete=True)
            except (Unseen, OSError, ValueError) as e:
                raise CannotWrite(str(e)) from e
        elif not params.create_directories and not path.parent.exists():
            raise CannotWrite(f"Parent directory does not exist: {path.parent}")

        diff = FileDiff(
            path=path,
            old_content=before.content if before else "",
            new_content=params.content,
            is_new_file=before is None,
        )
        return path, before, diff
