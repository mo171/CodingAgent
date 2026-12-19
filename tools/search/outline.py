"""The structure of one file as text: its classes and functions with line numbers."""

from __future__ import annotations
import difflib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from codeindex.parser import Symbol


def get_symbols(path: str, text: str) -> list[Symbol] | None:
    """The definitions in a file. None: the language is unknown, or a package missing."""
    try:
        from codeindex.languages import language_of, load_grammar
        from codeindex.parser import parse_code
    except ImportError:
        return None

    language = language_of(path)
    if language is None or load_grammar(language) is None:
        return None
    return parse_code(path, text.encode("utf-8")).symbols


def show_outline(name: str, text: str, symbols: list[Symbol]) -> str:
    line_count = text.removesuffix("\n").count("\n") + 1
    lines = [f"{name} ({line_count:,} lines)"]
    open_until: list[int] = []  # the last lines of the symbols around this one

    for symbol in symbols:
        while open_until and symbol.start_line > open_until[-1]:
            open_until.pop()
        indent = "  " * (len(open_until) + 1)
        lines.append(f"{indent}{show_place(symbol)}  {symbol.signature}")
        open_until.append(symbol.end_line)

    if not symbols:
        lines.append("  no functions or classes")
    return "\n".join(lines)


def show_place(symbol: Symbol) -> str:
    if symbol.start_line == symbol.end_line:
        return str(symbol.start_line)
    return f"{symbol.start_line}-{symbol.end_line}"


def find_symbols(symbols: list[Symbol], wanted: str) -> list[Symbol]:
    """By full name, or else by the last part, such as "check" for "Detector.check"."""
    for normalize in (str, str.lower):
        name = normalize(wanted.strip().replace("::", "."))
        for fits in (
            lambda symbol: normalize(symbol.qualified_name) == name,
            lambda symbol: f".{normalize(symbol.qualified_name)}".endswith(f".{name}"),
        ):
            if found := [symbol for symbol in symbols if fits(symbol)]:
                return found
    return []


def get_similar_names(symbols: list[Symbol], wanted: str) -> list[str]:
    names = list(dict.fromkeys(symbol.qualified_name for symbol in symbols))
    return difflib.get_close_matches(wanted, names, n=5, cutoff=0.4) or names[:10]
