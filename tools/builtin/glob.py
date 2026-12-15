from pathlib import Path
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from pydantic import BaseModel, Field

from utils.paths import IGNORED_DIRECTORIES, resolve_path


class GlobParams(BaseModel):
    pattern: str = Field(..., description="Glob pattern to match")
    path: str = Field(
        ".", description="Directory to search in (default: current directory)"
    )


class GlobTool(Tool):
    name = "glob"
    description = (
        "Find files matching a glob pattern. Supports ** for recursive matching."
    )
    kind = ToolKind.READ
    schema = GlobParams

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = GlobParams(**invocation.params)

        search_path = resolve_path(invocation.cwd, params.path)

        if not search_path.exists() or not search_path.is_dir():
            return ToolResult.error_result(f"Directory does not exist: {search_path}")

        try:
            matches = list(search_path.glob(params.pattern))
            matches = [
                p
                for p in matches
                if p.is_file() and not self._is_ignored(p, search_path, params.pattern)
            ]
        except Exception as e:
            return ToolResult.error_result(f"Error searching: {e}")

        if not matches:
            return ToolResult.success_result(
                f"No files found for pattern '{params.pattern}'",
                metadata={"path": str(search_path), "matches": 0},
            )

        output_lines = []

        for file_path in matches[:1000]:
            try:
                rel_path = file_path.relative_to(invocation.cwd)
            except Exception:
                rel_path = file_path

            output_lines.append(str(rel_path))

        if len(matches) > 1000:
            output_lines.append(f"...(limited to 1000 results)")

        return ToolResult.success_result(
            "\n".join(output_lines),
            metadata={
                "path": str(search_path),
                "matches": len(matches),
            },
        )

    def _is_ignored(self, path: Path, search_path: Path, pattern: str) -> bool:
        # A folder that the pattern names was asked for on purpose.
        folders = path.relative_to(search_path).parts[:-1]
        return any(
            folder in IGNORED_DIRECTORIES and folder not in pattern
            for folder in folders
        )
