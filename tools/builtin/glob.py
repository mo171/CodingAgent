from typing import Any
import asyncio
from pathlib import Path
import re

from pydantic import BaseModel, Field

from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from tools.search.report import count_by_folder
from utils.files import FileKind, classify, glob_to_regex, list_files
from utils.paths import resolve_path

# What one is most likely looking for comes first.
KIND_ORDER = [
    FileKind.CODE,
    FileKind.CONFIG,
    FileKind.TEST,
    FileKind.DOCS,
    FileKind.DATA,
    FileKind.SECRET,
    FileKind.GENERATED,
]


class GlobParams(BaseModel):
    pattern: str = Field(
        ...,
        description="Glob pattern, such as 'todo.py' (in any folder) or 'src/**/*.tsx'",
    )
    path: str = Field(
        ".", description="Directory to search in (default: current directory)"
    )


class GlobTool(Tool):
    name = "glob"
    description = (
        "Find files by name. Supports ** for any folders. Files that git ignores are "
        "left out, unless the pattern starts with their folder."
    )
    kind = ToolKind.READ
    schema = GlobParams

    MAX_FILES = 100

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(reads=(resolve_path(cwd, params.get("path") or "."),))

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = GlobParams(**invocation.params)
        search_path = resolve_path(invocation.cwd, params.path)

        if not search_path.is_dir():
            return ToolResult.error_result(f"Directory does not exist: {search_path}")
        return await asyncio.to_thread(
            self._run, params, search_path, Path(invocation.cwd).resolve()
        )

    def _run(self, params: GlobParams, search_path: Path, cwd: Path) -> ToolResult:
        note = ""
        pattern = glob_to_regex(params.pattern)
        names = list_files(search_path)
        found = [name for name in names if pattern.fullmatch(name)]

        if not found:
            found = self._find_in_ignored_folder(search_path, params.pattern)
        if not found:
            any_case = re.compile(pattern.pattern, re.IGNORECASE)
            found = [name for name in names if any_case.fullmatch(name)]
            note = "Nothing fits exactly. Found when ignoring case:\n"

        metadata = {"path": str(search_path), "matches": len(found)}
        if not found:
            return ToolResult.success_result(
                f"No files found for pattern '{params.pattern}'. "
                "Try only a part of the name, such as '*name*'.",
                metadata=metadata,
            )

        found.sort(key=lambda name: (KIND_ORDER.index(classify(name)), name))
        shown = [self._get_name(search_path / name, cwd) for name in found]
        output = note + "\n".join(shown[: self.MAX_FILES])
        if rest := shown[self.MAX_FILES :]:
            output += f"\n{len(rest):,} more files in: {count_by_folder(rest)}"

        return ToolResult.success_result(
            output, truncated=bool(rest), metadata=metadata
        )

    @staticmethod
    def _find_in_ignored_folder(search_path: Path, pattern: str) -> list[str]:
        """Files of a folder that is normally left out, but was named on purpose."""
        pattern = pattern.replace("\\", "/").removeprefix("./")
        folder, separator, _ = pattern.partition("/")
        is_name = separator and not re.search(r"[*?\[{]|^\.*$", folder)
        if not is_name or not (search_path / folder).is_dir():
            return []
        wanted = glob_to_regex(pattern)
        names = [f"{folder}/{name}" for name in list_files(search_path / folder)]
        return [name for name in names if wanted.fullmatch(name)]

    @staticmethod
    def _get_name(path: Path, cwd: Path) -> str:
        try:
            return path.relative_to(cwd).as_posix()
        except ValueError:
            return path.as_posix()
