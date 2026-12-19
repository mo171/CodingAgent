import asyncio
import os
from pathlib import Path
import re
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from pydantic import BaseModel, Field

from utils.paths import (
    IGNORED_DIRECTORIES,
    display_path_rel_to_cwd,
    is_binary_file,
    resolve_path,
)


class GrepParams(BaseModel):
    pattern: str = Field(..., description="Regular expression pattern to search for")
    path: str = Field(
        ".", description="File or directory to search in (default: current directory)"
    )
    case_insensitive: bool = Field(
        False,
        description="Case-insensitive search (default: false)",
    )


class GrepTool(Tool):
    name = "grep"
    description = "Search for a regex pattern in file contents. Returns matching lines with file paths and line numbers."
    kind = ToolKind.READ
    schema = GrepParams

    MAX_FILES = 20_000
    MAX_MATCHES = 500
    MAX_LINE_LENGTH = 500

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = GrepParams(**invocation.params)

        search_path = resolve_path(invocation.cwd, params.path)

        if not search_path.exists():
            return ToolResult.error_result(f"Path does not exist: {search_path}")

        try:
            flags = re.IGNORECASE if params.case_insensitive else 0
            pattern = re.compile(params.pattern, flags)
        except re.error as e:
            return ToolResult.error_result(f"Invalid regex pattern: {e}")

        # Reading thousands of files takes a while. Do not hold up everything else.
        return await asyncio.to_thread(
            self._search, params, pattern, search_path, invocation.cwd
        )

    def _search(
        self, params: GrepParams, pattern: re.Pattern, search_path: Path, cwd: Path
    ) -> ToolResult:
        files_left_out = False
        if search_path.is_dir():
            files, files_left_out = self._find_files(search_path)
        else:
            files = [search_path]

        output_lines = []
        matches = 0

        for file_path in files:
            try:
                content = file_path.read_text(encoding="utf-8")
            except Exception:
                continue

            lines = content.splitlines()
            file_matches = False

            # === path.py ===
            # 1: async def execute()
            # 30: async def execute()

            # === path2.py ===
            # 1: async def execute()
            # 30: async def execute()
            for i, line in enumerate(lines, start=1):
                if pattern.search(line):
                    matches += 1
                    if not file_matches:
                        rel_path = display_path_rel_to_cwd(str(file_path), cwd)
                        output_lines.append(f"=== {rel_path} ===")
                        file_matches = True

                    if len(line) > self.MAX_LINE_LENGTH:
                        line = line[: self.MAX_LINE_LENGTH] + "... [line truncated]"
                    output_lines.append(f"{i}:{line}")

                    if matches >= self.MAX_MATCHES:
                        break

            if file_matches:
                output_lines.append("")

            if matches >= self.MAX_MATCHES:
                output_lines.append(
                    f"... [stopped after {self.MAX_MATCHES} matches, "
                    "use a more specific pattern or path]"
                )
                break

        if not output_lines:
            output_lines.append(f"No matches found for pattern '{params.pattern}'")

        # Otherwise "no matches" would sound like "it does not exist".
        if files_left_out:
            output_lines.append(
                f"... [only the first {self.MAX_FILES} files were searched, "
                "use a more specific path]"
            )

        return ToolResult.success_result(
            "\n".join(output_lines),
            truncated=files_left_out or matches >= self.MAX_MATCHES,
            metadata={
                "path": str(search_path),
                "matches": matches,
                "files_searched": len(files),
            },
        )

    def _find_files(self, search_path: Path) -> tuple[list[Path], bool]:
        """The files to search, and whether there were too many to list all."""
        files = []

        for root, dirs, filenames in os.walk(search_path):
            dirs[:] = [
                d
                for d in dirs
                if d not in IGNORED_DIRECTORIES
            ]

            for filename in filenames:
                if filename.startswith("."):
                    continue

                # Holds the API key, which must not reach the model.
                if filename == "config.toml" and Path(root).name == ".ai-agent":
                    continue

                file_path = Path(root) / filename
                if not is_binary_file(file_path):
                    if len(files) >= self.MAX_FILES:
                        return files, True
                    files.append(file_path)

        return files, False
