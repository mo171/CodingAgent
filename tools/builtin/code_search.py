import asyncio
from collections import Counter
from collections.abc import Callable
from pathlib import Path, PurePosixPath
import re
import sqlite3
import textwrap
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from tools.search.outline import get_symbols, show_outline
from tools.search.report import count, count_by_folder
from utils.files import FileKind, classify, list_files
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
        description="What the code does, such as 'stop repeating the same action'",
    )
    path: str = Field(
        ".", description="Only search in this file or folder (default: everything)"
    )
    limit: int = Field(8, ge=1, le=20, description="Maximum number of results")


class SearchCodeTool(Tool):
    name = "search_code"
    description = (
        "Find functions and classes by a description in plain words, best first. It "
        "also finds other forms of a word, such as 'repeated' for 'repeating'. "
        "For names, patterns and complete lists, use grep."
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
    MOST_USED_FILES = 8
    OTHER_FILES = 40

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
        if file.stat().st_size > self.MAX_FILE_BYTES or is_binary_file(file):
            return ToolResult.error_result(f"{file} is too large or not a text file")

        text = file.read_bytes().decode("utf-8", errors="replace")
        symbols = get_symbols(file.name, text)
        if symbols is None:
            return ToolResult.error_result(
                f"No outline for {file.name}: its language is not supported. "
                "Use read_file or grep."
            )
        try:
            name = file.relative_to(Path(cwd).resolve()).as_posix()
        except ValueError:
            name = str(file)

        output = show_outline(name, text, symbols)
        return ToolResult.success_result(
            truncate_middle(output, self.MAX_FILE_CHARS),
            truncated=len(output) > self.MAX_FILE_CHARS,
            metadata={"path": str(file), "symbols": len(symbols)},
        )

    def _outline_folder(self, path: str) -> ToolResult:
        from codeindex.indexer import get_code_index

        files = get_code_index(self.config).list_symbols(path)
        metadata: dict[str, Any] = {"path": path, "files": len(files)}
        folder = Path(self.config.cwd).resolve() / path
        others = self._show_other_files(folder, len(files))
        if not files:
            return ToolResult.success_result(
                f"No code files in {path}\n\n{others}".rstrip(), metadata=metadata
            )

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
            # Folders three levels deep, or two, or at least one.
            *((self._count_files(files, path, levels), hint) for levels in (3, 2, 1)),
        ):
            output = "\n".join(lines) + note
            if len(output) <= self.MAX_FOLDER_CHARS:
                break

        parts = [truncate_middle(output, self.MAX_FOLDER_CHARS)]
        if note:
            parts.append(self._show_most_used(files))
        parts.append(others)
        return ToolResult.success_result(
            "\n\n".join(part for part in parts if part),
            truncated=bool(note),
            metadata=metadata,
        )

    def _show_other_files(self, folder: Path, code_files: int) -> str:
        """Documentation and settings: all of them where there is little code."""
        kinds = {FileKind.DOCS, FileKind.CONFIG, FileKind.SECRET}
        names = [
            name
            for name in list_files(folder)
            if classify(name) in kinds and not PurePosixPath(name).name.startswith(".")
        ]
        if code_files >= len(names):
            names = [name for name in names if "/" not in name]
        if not names:
            return ""

        names.sort(key=lambda name: (name.count("/"), name))
        shown = names[: self.OTHER_FILES]
        text = f"Other files: {', '.join(shown)}"
        if rest := names[self.OTHER_FILES :]:
            text += f", and more in {count_by_folder(rest)}"
        return text

    def _show_most_used(self, files: "dict[str, list[Symbol]]") -> str:
        """The files whose names appear in most others: the core of a project."""
        owners: dict[str, str | None] = {}
        for file, symbols in files.items():
            if classify(file) is not FileKind.TEST:
                for name in self._get_main_names(symbols):
                    # Words such as "submit" also appear without meaning this one.
                    if re.search(r"[A-Z_]", name.strip("_")):
                        # Defined in several files: it stands for none of them.
                        owners[name] = None if name in owners else file

        uses: Counter[str] = Counter()
        for file in files:
            path = Path(self.config.cwd).resolve() / file
            try:
                words = set(re.findall(r"\w+", path.read_text("utf-8", "replace")))
            except OSError:
                continue
            uses.update(
                name for name in words & owners.keys() if owners[name] not in {None, file}
            )

        names_of: dict[str, list[str]] = {}
        for name, _ in uses.most_common():
            names_of.setdefault(str(owners[name]), []).append(name)
        totals = {file: sum(uses[n] for n in names) for file, names in names_of.items()}
        best = sorted(totals, key=lambda file: (-totals[file], file))
        if not best:
            return ""
        return "Most used: " + ", ".join(
            f"{file} ({', '.join(names_of[file][: self.NAMES_PER_FILE])})"
            for file in best[: self.MOST_USED_FILES]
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
    def _count_files(files: dict[str, Any], path: str, levels: int) -> list[str]:
        """The folders below, with how many files each of them holds."""
        depth = len(PurePosixPath(path).parts) + levels
        counts = Counter(
            "/".join(PurePosixPath(file).parent.parts[:depth]) + "/" for file in files
        )
        return [
            f"{'./' if folder == '/' else folder} ({count(number, 'file')})"
            for folder, number in counts.items()
        ]
