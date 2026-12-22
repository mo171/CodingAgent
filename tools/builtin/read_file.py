from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from tools.search.outline import (
    find_symbols,
    get_similar_names,
    get_symbols,
    show_outline,
    show_place,
)
from utils.paths import is_binary_file, resolve_path
from utils.text import count_tokens, truncate_middle, truncate_text


class ReadFileParams(BaseModel):

    path: str = Field(
        ...,
        description="Path to the file to read (relative to working directory or absolute)",
    )

    offset: int = Field(
        1,
        ge=1,
        description="Line number to start reading from (1-based). Defaults to 1",
    )

    limit: int | None = Field(
        None,
        ge=1,
        description="Maximum number of lines to read. If not specified, reads the "
        "entire file, or gives an outline of a large code file.",
    )

    symbol: str | None = Field(
        None,
        description="Read only this function or class, such as 'LoopDetector.check'. "
        "Use it instead of offset and limit when you know the name",
    )


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read the contents of a text file. Returns the file content with line numbers. "
        "Read only what you need: give a symbol to read one function or class, or "
        "offset and limit for a part. "
        "Cannot read binary files (images, executables, etc.)."
    )
    kind = ToolKind.READ

    schema = ReadFileParams

    MAX_FILE_SIZE = 1024 * 1024 * 10
    # Less than the conversation shows of one result, so nothing is cut twice.
    MAX_OUTPUT_TOKENS = 12_000
    MAX_OUTPUT_CHARS = 45_000
    MAX_LINE_CHARS = 5_000

    # Most of a large file does not matter for the question. Measured on real
    # commits: the functions that change are about a third of their files.
    LARGE_FILE_TOKENS = 5_000
    MAX_OUTLINE_CHARS = 20_000
    MAX_SAME_NAMES = 3

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(reads=(resolve_path(cwd, params.get("path") or "."),))

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = ReadFileParams(**invocation.params)
        path = resolve_path(invocation.cwd, params.path)

        if not path.exists():
            return ToolResult.error_result(f"File not found: {path}")

        if not path.is_file():
            return ToolResult.error_result(f"Path is not a file: {path}")

        file_size = path.stat().st_size

        if file_size > self.MAX_FILE_SIZE:
            return ToolResult.error_result(
                f"File too large ({file_size / (1024*1024):.1f}MB). "
                f"Maximum is {self.MAX_FILE_SIZE / (1024*1024):.0f}MB."
            )

        if is_binary_file(path):
            file_size_mb = file_size / (1024 * 1024)
            size_str = (
                f"{file_size_mb:.2f}MB" if file_size_mb >= 1 else f"{file_size} bytes"
            )
            return ToolResult.error_result(
                f"Cannot read binary file: {path.name} ({size_str}) "
                f"This tool only reads text files."
            )

        try:
            text = invocation.workspace.read(path)
            content = text.content

            # Only "\n" ends a line, as for grep and the parser. The numbers must agree.
            lines = content.removesuffix("\n").split("\n") if content else []
            total_lines = len(lines)

            if total_lines == 0:
                return ToolResult.success_result(
                    "File is empty.",
                    metadata={
                        "lines": 0,
                    },
                )

            if params.symbol:
                result = self._read_symbol(path, content, lines, params.symbol)
                if result.success:
                    first, last = result.metadata["first_symbol"]
                    last = 0 if result.truncated else last
                    invocation.workspace.mark_seen(path, text, first, last)
                return result

            if params.offset == 1 and params.limit is None:
                if outline := self._outline_large_file(path, params.path, content):
                    # It knows the file, but not a single line of it.
                    invocation.workspace.mark_seen(path, text, 1, 0)
                    return outline

            if params.offset > total_lines:
                return ToolResult.error_result(
                    f"offset {params.offset} is past the end of the file, "
                    f"which has {total_lines} lines"
                )

            start_idx = max(0, params.offset - 1)

            if params.limit is not None:
                end_idx = min(start_idx + params.limit, total_lines)
            else:
                end_idx = total_lines

            shown = self._number_lines(lines[start_idx:end_idx], start_idx + 1)
            truncated = len(shown) < end_idx - start_idx
            end_idx = start_idx + len(shown)

            invocation.workspace.mark_seen(path, text, start_idx + 1, end_idx)

            output = "\n".join(shown)
            if start_idx > 0 or end_idx < total_lines:
                output = (
                    f"Showing lines {start_idx+1}-{end_idx} of {total_lines}\n\n{output}"
                )
            if truncated:
                output += (
                    f"\n... [{total_lines - end_idx} more lines. "
                    f"Go on with offset={end_idx + 1}]"
                )

            return ToolResult.success_result(
                output=output,
                truncated=truncated,
                metadata={
                    "path": str(path),
                    "total_lines": total_lines,
                    "shown_start": start_idx + 1,
                    "shown_end": end_idx,
                },
            )
        except Exception as e:
            return ToolResult.error_result(f"Failed to read file: {e}")

    def _number_lines(self, lines: list[str], first: int) -> list[str]:
        """The lines with their numbers, as many as fit. At least one."""
        shown: list[str] = []
        tokens = characters = 0
        for number, line in enumerate(lines, first):
            # A single line can be a whole minified program.
            line = truncate_middle(f"{number:6}|{line}", self.MAX_LINE_CHARS)
            tokens += count_tokens(line, self.config.model_name) + 1
            characters += len(line) + 1
            if shown and (
                tokens > self.MAX_OUTPUT_TOKENS or characters > self.MAX_OUTPUT_CHARS
            ):
                break
            shown.append(line)
        return shown

    def _outline_large_file(
        self, path: Path, shown_path: str, content: str
    ) -> ToolResult | None:
        """The structure instead of the content, if the file is large enough for that."""
        tokens = count_tokens(content, self.config.model_name)
        if tokens <= self.LARGE_FILE_TOKENS:
            return None
        symbols = get_symbols(path.name, content)
        if not symbols:
            return None

        outline = show_outline(shown_path, content, symbols)
        return ToolResult.success_result(
            f"This file is large (about {tokens:,} tokens), so here is its outline. "
            "Read the parts you need with symbol, or with offset and limit.\n\n"
            + truncate_middle(outline, self.MAX_OUTLINE_CHARS),
            truncated=True,
            metadata={"path": str(path), "outline": True},
        )

    def _read_symbol(
        self, path: Path, content: str, lines: list[str], wanted: str
    ) -> ToolResult:
        symbols = get_symbols(path.name, content)
        if not symbols:
            return ToolResult.error_result(
                f"Cannot find functions and classes in {path.name}. "
                "Use offset and limit instead of symbol."
            )

        found = find_symbols(symbols, wanted)
        if not found:
            similar = ", ".join(get_similar_names(symbols, wanted))
            return ToolResult.error_result(
                f"No '{wanted}' in {path.name}. Similar names: {similar}"
            )
        if len(found) > self.MAX_SAME_NAMES:
            places = ", ".join(f"{s.qualified_name} ({show_place(s)})" for s in found)
            return ToolResult.error_result(
                f"{len(found)} definitions fit '{wanted}': {places}. "
                "Give the full name, or use offset and limit."
            )

        parts = [
            "\n".join(
                f"{number:6}|{lines[number - 1]}"
                for number in range(symbol.start_line, symbol.end_line + 1)
            )
            for symbol in found
        ]
        output = "\n\n".join(parts)
        shortened = truncate_text(
            output, self.config.model_name, self.MAX_OUTPUT_TOKENS
        )
        places = ", ".join(show_place(symbol) for symbol in found)
        return ToolResult.success_result(
            f"Showing lines {places} of {len(lines)}\n\n{shortened}",
            truncated=shortened != output,
            metadata={
                "path": str(path),
                "total_lines": len(lines),
                "shown_start": found[0].start_line,
                "shown_end": found[-1].end_line,
                "first_symbol": (found[0].start_line, found[0].end_line),
            },
        )
