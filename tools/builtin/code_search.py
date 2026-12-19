import asyncio
from collections import Counter
from collections.abc import Callable
from pathlib import Path, PurePosixPath
import sqlite3
import textwrap
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from utils.paths import is_binary_file, resolve_path
from utils.text import truncate_middle

# codeindex is imported only when a tool runs. Someone who updated without
# installing the new packages can then still use everything else.
if TYPE_CHECKING:
    from codeindex.parser import Symbol
    from codeindex.search import SearchResult

FALLBACK = "Use grep, glob and read_file instead."


async def _run_with_index(work: Callable[[], ToolResult]) -> ToolResult:
    """Run in a thread, and turn a broken index into advice the model can follow."""
    try:
        # The first search of a large project reads every file.
        return await asyncio.to_thread(work)
    except ImportError as e:
        return ToolResult.error_result(
            f"A package is missing ({e}). Ask the user to run "
            f"'pip install -r requirements.txt'. {FALLBACK}"
        )
    except (sqlite3.Error, OSError) as e:
        return ToolResult.error_result(f"The code index cannot be used: {e}. {FALLBACK}")


def _get_index_path(cwd: Path, path: str) -> str:
    """The path as the index stores it. Raises ValueError with the reason if it cannot."""
    target = resolve_path(cwd, path)
    if not target.exists():
        raise ValueError(f"Path does not exist: {target}")
    try:
        return target.relative_to(Path(cwd).resolve()).as_posix()
    except ValueError:
        raise ValueError(
            f"{target} is outside the working directory, which is all that is indexed. "
            f"{FALLBACK}"
        ) from None


class SearchCodeParams(BaseModel):
    query: str = Field(
        ...,
        description="What the code does, or names it may contain, such as 'retry after a failed request'",
    )
    path: str = Field(
        ".", description="Only search in this file or folder (default: everything)"
    )
    limit: int = Field(8, ge=1, le=20, description="Maximum number of results")


class SearchCodeTool(Tool):
    name = "search_code"
    description = (
        "Find code by what it does when you do not know the exact text. Returns the "
        "functions and classes that fit best, with file and line numbers. "
        "For exact text or a complete list of matches, use grep."
    )
    kind = ToolKind.READ
    schema = SearchCodeParams

    FIRST_LINES = 3
    MATCHING_LINES = 4
    MAX_LINE_LENGTH = 160

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = SearchCodeParams(**invocation.params)
        try:
            path = _get_index_path(invocation.cwd, params.path)
        except ValueError as e:
            return ToolResult.error_result(str(e))

        return await _run_with_index(lambda: self._search(params, path))

    def _search(self, params: SearchCodeParams, path: str) -> ToolResult:
        from codeindex.indexer import get_code_index
        from codeindex.text import query_words, split_name

        results = get_code_index(self.config).search(params.query, path, params.limit)
        if not results:
            return ToolResult.success_result(
                f"No code found for '{params.query}'. Try other words, "
                "or grep for exact text.",
                metadata={"results": 0},
            )

        words = {
            part.lower()
            for word in query_words(params.query)
            for part in (word, *split_name(word).split())
            if len(part) > 2
        }
        return ToolResult.success_result(
            "\n\n".join(self._show(result, words) for result in results),
            metadata={"results": len(results)},
        )

    def _show(self, result: "SearchResult", words: set[str]) -> str:
        from codeindex.languages import CONTAINERS

        what = f"{result.kind} {result.symbol}".strip()
        shown = [f"{result.path}:{result.start_line}-{result.end_line}  {what}"]
        # A class is stored without the code of its methods: its lines are not
        # the lines of the file.
        has_line_numbers = result.kind not in CONTAINERS
        matching = 0
        last_index = -1

        for index, line in enumerate(textwrap.dedent(result.text).split("\n")):
            if not line.strip():
                continue
            if index >= self.FIRST_LINES:
                if matching == self.MATCHING_LINES:
                    break
                if not any(word in line.lower() for word in words):
                    continue
                matching += 1

            if index > last_index + 1:
                shown.append("  ...")
            last_index = index
            if len(line) > self.MAX_LINE_LENGTH:
                line = line[: self.MAX_LINE_LENGTH] + "..."
            number = result.start_line + index if has_line_numbers else ""
            shown.append(f"{number:>4}| {line}")

        return "\n".join(shown)


class CodeOutlineParams(BaseModel):
    path: str = Field(
        ".", description="File or folder to outline (default: the whole project)"
    )


class CodeOutlineTool(Tool):
    name = "code_outline"
    description = (
        "Show the structure of code without reading it. For a file: its classes, "
        "functions and their signatures with line numbers. For a folder: its files "
        "with their main names. Use it before reading a large file."
    )
    kind = ToolKind.READ
    schema = CodeOutlineParams

    MAX_FOLDER_CHARS = 4_000  # about 1,000 tokens
    MAX_FILE_CHARS = 30_000
    MAX_FILE_BYTES = 10_000_000
    NAMES_PER_FILE = 4

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = CodeOutlineParams(**invocation.params)
        target = resolve_path(invocation.cwd, params.path)
        if target.is_file():
            return await _run_with_index(
                lambda: self._outline_file(target, invocation.cwd)
            )

        try:
            path = _get_index_path(invocation.cwd, params.path)
        except ValueError as e:
            return ToolResult.error_result(str(e))
        return await _run_with_index(lambda: self._outline_folder(path))

    def _outline_file(self, file: Path, cwd: Path) -> ToolResult:
        from codeindex.languages import LANGUAGES, language_of
        from codeindex.parser import parse_code

        if language_of(file.name) is None:
            return ToolResult.error_result(
                f"No outline for {file.name}: only {', '.join(LANGUAGES)} are "
                "supported. Use read_file or grep."
            )
        if file.stat().st_size > self.MAX_FILE_BYTES or is_binary_file(file):
            return ToolResult.error_result(f"{file} is too large or not a text file")

        source = file.read_bytes()
        symbols = parse_code(file.name, source).symbols
        try:
            name = file.relative_to(Path(cwd).resolve()).as_posix()
        except ValueError:
            name = str(file)

        lines = [f"{name} ({len(source.splitlines())} lines)"]
        open_until: list[int] = []  # the last lines of the symbols around this one
        for symbol in symbols:
            while open_until and symbol.start_line > open_until[-1]:
                open_until.pop()
            indent = "  " * (len(open_until) + 1)
            # A one-line symbol may share its line with the one around it.
            place = (
                f"{symbol.start_line}-{symbol.end_line}"
                if symbol.end_line > symbol.start_line
                else str(symbol.start_line)
            )
            lines.append(f"{indent}{place}  {symbol.signature}")
            open_until.append(symbol.end_line)

        if not symbols:
            lines.append("  no functions or classes")
        output = "\n".join(lines)
        return ToolResult.success_result(
            truncate_middle(output, self.MAX_FILE_CHARS),
            truncated=len(output) > self.MAX_FILE_CHARS,
            metadata={"path": str(file), "symbols": len(symbols)},
        )

    def _outline_folder(self, path: str) -> ToolResult:
        from codeindex.indexer import get_code_index

        files = get_code_index(self.config).list_symbols(path)
        metadata: dict[str, Any] = {"path": path, "files": len(files)}
        if not files:
            return ToolResult.success_result(f"No code files in {path}", metadata=metadata)

        names = {file: self._get_main_names(symbols) for file, symbols in files.items()}
        few = {
            file: own[: self.NAMES_PER_FILE]
            + (["..."] if len(own) > self.NAMES_PER_FILE else [])
            for file, own in names.items()
        }
        hint = "\n(shortened: pass a folder or file as path to see more)"

        # The most detailed version that is still short enough.
        for lines, note in (
            (self._list_files(names), ""),
            (self._list_files(few), hint),
            (list(files), hint),
            (self._count_files(files, path), hint),
        ):
            output = "\n".join(lines) + note
            if len(output) <= self.MAX_FOLDER_CHARS:
                break

        return ToolResult.success_result(
            truncate_middle(output, self.MAX_FOLDER_CHARS),
            truncated=bool(note),
            metadata=metadata,
        )

    @staticmethod
    def _get_main_names(symbols: "list[Symbol]") -> list[str]:
        names = [s.name for s in symbols if s.qualified_name == s.name]
        # Private ones last: they are the first to go when the list is shortened.
        return sorted(dict.fromkeys(names), key=lambda name: name.startswith("_"))

    @staticmethod
    def _list_files(names: dict[str, list[str]]) -> list[str]:
        return [
            f"{file}: {', '.join(own)}" if own else file for file, own in names.items()
        ]

    @staticmethod
    def _count_files(files: dict[str, Any], path: str) -> list[str]:
        """The folders directly below, with how many files each of them holds."""
        depth = len(PurePosixPath(path).parts)
        counts: Counter[str] = Counter()
        for file in files:
            parts = PurePosixPath(file).parts
            is_direct = len(parts) == depth + 1
            counts[file if is_direct else "/".join(parts[: depth + 1]) + "/"] += 1
        return [
            f"{name} ({count} files)" if name.endswith("/") else name
            for name, count in counts.items()
        ]
