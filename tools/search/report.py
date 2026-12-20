"""Writes what a search found, so that a model reads much that matters and little else.

Nothing is left out silently: every matching file is shown, named or counted.
"""

from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
import re
from typing import TYPE_CHECKING

from tools.search.ranking import MatchedFile
from utils.files import FileKind

if TYPE_CHECKING:
    from codeindex.parser import Symbol

    # A function and the lines in it that match.
    Group = tuple[Symbol | None, list[int]]

MAX_LINE_LENGTH = 200

# A search with few matches is answered completely. Guessed words also match by
# chance, so their limit is lower.
COMPLETE_MATCHES = 40
COMPLETE_MATCHES_OF_GUESSES = 15

# Otherwise only files that are almost as good as the best one are shown.
SHARE_OF_BEST = 0.65
SHOWN_FILES = 8
SHOWN_SYMBOLS = 3
SHOWN_LINES = 3
MAX_DETAIL_CHARS = 7_000
LISTED_FILES = 20
LISTED_SYMBOLS = 2

FILES_PER_PAGE = 100
LINES_PER_PAGE = 200


@dataclass
class SearchResults:
    """Everything one search found."""

    terms: list[re.Pattern[str]]
    ignores_case: bool
    files: list[MatchedFile] = field(default_factory=list)  # best first
    weights: list[float] = field(default_factory=list)  # one for each term
    searched: int = 0
    characters: int = 0
    too_large: list[str] = field(default_factory=list)
    stopped_early: bool = False

    @property
    def matches(self) -> int:
        return sum(len(file.matches) for file in self.files)


def show_ranked(results: SearchResults, context: int) -> tuple[str, bool]:
    """The best matches, and whether that is everything there is."""
    is_guess = len(results.terms) > 1
    limit = COMPLETE_MATCHES_OF_GUESSES if is_guess else COMPLETE_MATCHES
    show_all = results.matches <= limit

    blocks: list[str] = []
    size = 0
    for file in results.files:
        if not show_all and (
            file.score < SHARE_OF_BEST * results.files[0].score
            or len(blocks) == SHOWN_FILES
        ):
            break
        block = _show_file(results, file, context, show_all)
        if blocks and size + len(block) > MAX_DETAIL_CHARS:
            break
        blocks.append(block)
        size += len(block)

    others = results.files[len(blocks) :]
    summary = _show_summary(results)
    if others:
        summary += f". Best {len(blocks)} shown, the others listed below"
        return (
            "\n\n".join(
                [
                    summary,
                    *blocks,
                    _list_others(results, others),
                    "Not what you need? Use other words, or narrow with path or glob. "
                    "For complete lists: output_mode='files_with_matches' or 'content'.",
                ]
            ),
            False,
        )

    hint = _suggest_reading(results.files)
    return "\n\n".join([summary, *blocks, *([hint] if hint else [])]), show_all


def show_files(results: SearchResults, offset: int) -> tuple[str, bool]:
    page = results.files[offset : offset + FILES_PER_PAGE]
    lines = [f"{file.path} ({len(file.matches)})" for file in page]
    return _show_page(
        results, lines, offset, FILES_PER_PAGE, len(results.files), "files"
    )


def show_content(results: SearchResults, context: int, offset: int) -> tuple[str, bool]:
    lines: list[str] = []
    position = 0  # of the first match of a file among all matches

    for file in results.files:
        numbers = list(file.matches)
        start = max(0, offset - position)
        end = max(0, offset + LINES_PER_PAGE - position)
        position += len(numbers)
        if not numbers[start:end]:
            continue

        lines.append(file.path)
        if file.kind is FileKind.SECRET:
            lines.append(f"  {_hide(file)}")
        else:
            lines += _show_lines(results, file, numbers[start:end], context)

    return _show_page(
        results, lines, offset, LINES_PER_PAGE, results.matches, "matches"
    )


def _show_page(
    results: SearchResults,
    lines: list[str],
    offset: int,
    page_size: int,
    total: int,
    what: str,
) -> tuple[str, bool]:
    if not lines:
        return f"No entries at this offset, there are only {total:,} {what}", True

    shown = [_show_summary(results), *lines]
    is_last = offset + page_size >= total
    if not is_last:
        shown.append(f"... more {what}: offset={offset + page_size}")
    return "\n".join(shown), is_last and offset == 0


def count(number: int, what: str) -> str:
    if number == 1:
        return f"1 {what}"
    return f"{number:,} {what}{'es' if what.endswith('match') else 's'}"


def _show_summary(results: SearchResults) -> str:
    matches, files = count(results.matches, "match"), count(len(results.files), "file")
    return f"{matches} in {files}" + (" (ignoring case)" if results.ignores_case else "")


def _show_file(
    results: SearchResults, file: MatchedFile, context: int, show_all: bool
) -> str:
    if file.kind is FileKind.SECRET:
        return f"{file.path}\n  {_hide(file)}"

    groups = _group_by_symbol(file)
    if not show_all:
        best = _sort_groups(results, file, groups)[:SHOWN_SYMBOLS]
        groups = [group for group in groups if group in best]  # in the order of the file

    shown = [file.path]
    hidden = len(file.matches)
    for symbol, numbers in groups:
        if symbol:
            place = f"{symbol.start_line}-{symbol.end_line}"
            shown.append(f"  {place}  {symbol.kind} {symbol.qualified_name}")
        elif file.symbols:
            shown.append("  outside functions")

        if not show_all:
            numbers = sorted(numbers, key=lambda n: -_score_line(results, file, n))
            numbers = sorted(numbers[:SHOWN_LINES])
        hidden -= len(numbers)
        shown += _show_lines(results, file, numbers, context)

    if hidden:
        shown.append(f"  (+{count(hidden, 'more match')} in this file)")
    return "\n".join(shown)


def _group_by_symbol(file: MatchedFile) -> list[Group]:
    """The matching lines of every function. None stands for code outside of them."""
    groups: dict[int, Group] = {}
    for number in file.matches:
        symbol = _find_symbol(file.symbols, number)
        groups.setdefault(id(symbol), (symbol, []))[1].append(number)
    return list(groups.values())


def _sort_groups(
    results: SearchResults, file: MatchedFile, groups: list[Group]
) -> list[Group]:
    return sorted(groups, key=lambda group: -_score_group(results, file, *group))


def _score_line(results: SearchResults, file: MatchedFile, number: int) -> float:
    return sum(results.weights[term] for term in file.matches[number])


def _score_group(
    results: SearchResults, file: MatchedFile, symbol: Symbol | None, numbers: list[int]
) -> float:
    terms = set().union(*(file.matches[number] for number in numbers))
    score = sum(results.weights[term] for term in terms)
    if symbol and symbol.start_line in file.matches:
        score *= 2  # its own name matches
    return score + len(numbers) / 1000


def _show_lines(
    results: SearchResults, file: MatchedFile, numbers: list[int], context: int
) -> list[str]:
    wanted = {
        near
        for number in numbers
        for near in range(number - context, number + context + 1)
        if 1 <= near <= len(file.lines)
    }
    return [
        f"  {number:>4}{'|' if number in file.matches else '-'} "
        + _shorten(results, file, number)
        for number in sorted(wanted)
    ]


def _shorten(results: SearchResults, file: MatchedFile, number: int) -> str:
    line = file.lines[number - 1].strip()
    if len(line) <= MAX_LINE_LENGTH:
        return line

    start = 0
    if number in file.matches:  # keep the part around the match
        found = results.terms[min(file.matches[number])].search(line)
        start = max(0, (found.start() if found else 0) - MAX_LINE_LENGTH // 2)
    end = start + MAX_LINE_LENGTH
    before, after = "..." if start else "", "..." if end < len(line) else ""
    return before + line[start:end] + after


def _hide(file: MatchedFile) -> str:
    return (
        f"({count(len(file.matches), 'match')}, not shown: "
        "this file may hold passwords or keys)"
    )


def _list_others(results: SearchResults, files: list[MatchedFile]) -> str:
    lines = ["Also matched (lines), with the functions that fit best:"]
    for file in files[:LISTED_FILES]:
        groups = _sort_groups(results, file, _group_by_symbol(file))
        names = [symbol.qualified_name for symbol, _ in groups if symbol]
        names = list(dict.fromkeys(names))[:LISTED_SYMBOLS]
        line = f"{file.path} ({len(file.matches)})"
        lines.append(f"{line}: {', '.join(names)}" if names else line)

    if rest := files[LISTED_FILES:]:
        lines.append(f"And more files in: {count_by_folder([f.path for f in rest])}")
    return "\n".join(lines)


def count_by_folder(paths: list[str]) -> str:
    folders = Counter(_get_top_folder(path) for path in paths)
    return ", ".join(
        f"{folder} ({count(number, 'file')})" for folder, number in folders.most_common()
    )


def _get_top_folder(path: str) -> str:
    folders = PurePosixPath(path).parent.parts
    return "/".join(folders[:2]) + "/" if folders else "./"


def _suggest_reading(files: list[MatchedFile]) -> str | None:
    """When everything is inside one function, say how to read just that."""
    if len(files) != 1:
        return None
    names = {
        symbol.qualified_name if symbol else None
        for symbol in (_find_symbol(files[0].symbols, n) for n in files[0].matches)
    }
    if len(names) != 1 or None in names:
        return None
    return f'To read it: read_file(path="{files[0].path}", symbol="{names.pop()}")'


def _find_symbol(symbols: list[Symbol], line: int) -> Symbol | None:
    """The innermost definition around a line."""
    around = [s for s in symbols if s.start_line <= line <= s.end_line]
    return min(around, key=lambda s: s.end_line - s.start_line, default=None)
