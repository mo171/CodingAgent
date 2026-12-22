from typing import Any
import asyncio
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, Field

from safety.effects import Effects
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from tools.search.ranking import MatchedFile, Ranking, split_alternatives
from tools.search.report import (
    SearchResults,
    count,
    show_content,
    show_files,
    show_ranked,
)
from utils.files import FileKind, classify, glob_to_regex, list_files
from utils.paths import is_binary_file, resolve_path


class GrepParams(BaseModel):
    pattern: str = Field(
        ...,
        description="Regular expression. If you do not know the name, give several "
        "likely words, such as 'loop|repeat|retry': the files that fit best come first",
    )
    path: str = Field(
        ".", description="File or directory to search in (default: current directory)"
    )
    glob: str | None = Field(
        None,
        description="Only search files that fit, such as '*.tsx' or 'src/**/*.py'",
    )
    case_insensitive: bool | None = Field(
        None,
        description="Ignore case (default: only for several lowercase words)",
    )
    output_mode: Literal["ranked", "files_with_matches", "content"] = Field(
        "ranked",
        description="'ranked': the best matches with their functions. For complete "
        "lists: 'files_with_matches', or 'content' for every line",
    )
    context: int = Field(0, ge=0, le=10, description="Lines to show around each match")
    offset: int = Field(
        0, ge=0, description="Entries to skip, for the next page of a complete list"
    )


class GrepTool(Tool):
    name = "grep"
    description = (
        "Search file contents with a regular expression. The files that fit best come "
        "first, with the functions that contain the matches. All other matching files "
        "are listed below them."
    )
    kind = ToolKind.READ
    schema = GrepParams

    MAX_FILES = 50_000
    MAX_FILE_BYTES = 2_000_000
    # Tables of numbers take long to search, and hardly ever hold the answer.
    MAX_DATA_FILE_BYTES = 200_000

    # Reading definitions takes a little time, so only likely files are parsed.
    PARSED_FILES = 30

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(reads=(resolve_path(cwd, params.get("path") or "."),))

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = GrepParams(**invocation.params)
        search_path = resolve_path(invocation.cwd, params.path)

        if not search_path.exists():
            return ToolResult.error_result(f"Path does not exist: {search_path}")
        try:
            re.compile(params.pattern)
        except re.error as e:
            return ToolResult.error_result(f"Invalid regex pattern: {e}")

        # Reading thousands of files takes a while. Do not hold up everything else.
        return await asyncio.to_thread(
            self._run, params, search_path, Path(invocation.cwd).resolve()
        )

    def _run(self, params: GrepParams, search_path: Path, cwd: Path) -> ToolResult:
        paths = self._find_files(search_path, params.glob)
        alternatives = split_alternatives(params.pattern)

        ignores_case = params.case_insensitive
        if ignores_case is None:
            is_lowercase = params.pattern == params.pattern.lower()
            ignores_case = len(alternatives) > 1 and is_lowercase

        results = self._search(alternatives, ignores_case, search_path, cwd, paths)
        if not results.files and not ignores_case and params.case_insensitive is None:
            results = self._search(alternatives, True, search_path, cwd, paths)
        self._rank(results)

        if not results.files:
            output, is_complete = self._show_nothing(params, results), True
        elif params.output_mode == "files_with_matches":
            output, is_complete = show_files(results, params.offset)
        elif params.output_mode == "content":
            output, is_complete = show_content(results, params.context, params.offset)
        else:
            output, is_complete = show_ranked(results, params.context)

        notes = self._get_notes(results)
        return ToolResult.success_result(
            "\n".join([output, *notes]),
            truncated=bool(notes) or not is_complete,
            metadata={
                "path": str(search_path),
                "matches": results.matches,
                "files_searched": results.searched,
            },
        )

    @staticmethod
    def _find_files(search_path: Path, glob: str | None) -> list[Path]:
        if search_path.is_file():
            return [search_path]
        names = list_files(search_path)
        if glob:
            wanted = glob_to_regex(glob)
            names = [name for name in names if wanted.fullmatch(name)]
        return [search_path / name for name in sorted(names)]

    def _search(
        self,
        alternatives: list[str],
        ignores_case: bool,
        search_path: Path,
        cwd: Path,
        paths: list[Path],
    ) -> SearchResults:
        flags = re.IGNORECASE if ignores_case else 0
        results = SearchResults(
            [re.compile(alternative, flags) for alternative in alternatives],
            ignores_case,
        )
        is_named = paths == [search_path]  # the model asked for exactly this file

        for path in paths:
            if results.searched >= self.MAX_FILES:
                results.stopped_early = True
                break
            try:
                # A link could lead out of the project, to a file nobody meant to share.
                if not path.is_file() or (path.is_symlink() and not is_named):
                    continue
                name = _get_name(path, cwd)
                if path.stat().st_size > self._get_size_limit(name) and not is_named:
                    if not is_binary_file(path):  # a video is no place to look
                        results.too_large.append(name)
                    continue
                source = path.read_bytes()
            except OSError:
                continue
            if b"\0" in source[:8192]:
                continue

            results.searched += 1
            results.characters += len(source)
            file = _search_file(name, source, results.terms)
            if file:
                results.files.append(file)

        return results

    def _get_size_limit(self, name: str) -> int:
        is_table = classify(name) in {FileKind.DATA, FileKind.GENERATED}
        if is_table and not name.endswith(".ipynb"):  # notebooks hold code
            return self.MAX_DATA_FILE_BYTES
        return self.MAX_FILE_BYTES

    def _rank(self, results: SearchResults) -> None:
        if not results.files:
            return
        ranking = Ranking(
            # Paths and names are compared by word, whatever their case.
            [re.compile(term.pattern, re.IGNORECASE) for term in results.terms],
            results.files,
            results.searched,
            results.characters / results.searched,
        )
        results.weights = ranking.weights

        def sort() -> None:
            for file in results.files:
                file.score = ranking.score(file)
            results.files.sort(key=lambda file: (-file.score, file.path))

        sort()
        _add_symbols(results.files[: self.PARSED_FILES])
        sort()

    @staticmethod
    def _show_nothing(params: GrepParams, results: SearchResults) -> str:
        text = f"No matches found for pattern '{params.pattern}'"
        text += f" in {count(results.searched, 'file')}"
        if params.glob:
            text += f" that fit '{params.glob}'"
        if results.ignores_case:
            text += ", ignoring case"
        return text + ". Try fewer or other words, or another path."

    def _get_notes(self, results: SearchResults) -> list[str]:
        notes = []
        if results.too_large:
            if len(results.too_large) <= 3:
                what = ", ".join(results.too_large)
            else:
                types = sorted({Path(name).suffix for name in results.too_large})
                what = f"{len(results.too_large)} files ({', '.join(types[:5])})"
            notes.append(f"Too large to search: {what}. To search one, give it as path.")
        if results.stopped_early:
            notes.append(
                f"... [only the first {self.MAX_FILES} files were searched, "
                "use a more specific path]"
            )
        return notes


def _get_name(path: Path, cwd: Path) -> str:
    try:
        return path.relative_to(cwd).as_posix()
    except ValueError:
        return path.as_posix()


def _search_file(
    name: str, source: bytes, terms: list[re.Pattern[str]]
) -> MatchedFile | None:
    # Only "\n" ends a line, as for the parser, so that the line numbers agree.
    text = source.decode("utf-8", errors="replace").replace("\r\n", "\n")
    lines = text.split("\n")
    matches: dict[int, set[int]] = {}
    counts = [0] * len(terms)

    lowercase_text = text.lower()

    for index, term in enumerate(terms):
        numbers = _find_lines(term, text, lowercase_text, lines)
        counts[index] = len(numbers)
        for number in numbers:
            matches.setdefault(number, set()).add(index)

    if not matches:
        return None
    return MatchedFile(
        name, classify(name), lines, dict(sorted(matches.items())), counts
    )


def _find_lines(
    term: re.Pattern[str], text: str, lowercase_text: str, lines: list[str]
) -> list[int]:
    """The numbers of the lines that match. Trying every line by itself is slow."""
    if re.fullmatch(r"[A-Za-z0-9_ ]+", term.pattern):
        if term.flags & re.IGNORECASE:
            return _find_lines_with_word(term.pattern.lower(), lowercase_text)
        return _find_lines_with_word(term.pattern, text)

    # Most files do not match at all. Only patterns that look at what surrounds a
    # match, such as "(?!x)" or "\\Z", could match a line but not the whole text.
    looks_around = re.search(r"\(\?(?!:)|\\[AZzbB]", term.pattern)
    if not looks_around:
        if not re.search(term.pattern, text, term.flags | re.MULTILINE):
            return []
    return [number for number, line in enumerate(lines, 1) if term.search(line)]


def _find_lines_with_word(word: str, text: str) -> list[int]:
    numbers = []
    number, counted_to = 1, 0
    position = text.find(word)
    while position >= 0:
        number += text.count("\n", counted_to, position)
        numbers.append(number)
        counted_to = text.find("\n", position)
        if counted_to < 0:
            break
        position = text.find(word, counted_to)
    return numbers


def _add_symbols(files: list[MatchedFile]) -> None:
    try:
        from codeindex.languages import language_of
        from codeindex.parser import parse_code
    except ImportError:
        return  # the parser packages are missing: the matches are still useful

    for file in files:
        if language_of(file.path) and file.kind is not FileKind.SECRET:
            source = "\n".join(file.lines).encode("utf-8")
            file.symbols = parse_code(file.path, source)
