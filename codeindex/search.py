"""Finds the pieces of code that fit a question best, by keyword."""

from dataclasses import dataclass
import re
import sqlite3

from codeindex.store import in_folder
from codeindex.text import query_words, split_name

MAX_QUERY_WORDS = 30
CANDIDATES = 100

# How much a match counts in: names, path, words, text.
COLUMN_WEIGHTS = "5.0, 3.0, 1.0, 1.0"

# Tests repeat the words of the code they test, and more often.
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_|[._-](test|spec)s?\.")
TEST_FACTOR = 0.5
NAME_FACTOR = 3.0


@dataclass
class SearchResult:
    path: str
    symbol: str
    kind: str
    start_line: int
    end_line: int
    text: str


def build_match(words: list[str]) -> str:
    """Quoted words are searched as they are, so no text can be a command."""
    terms: list[str] = []
    for word in words[:MAX_QUERY_WORDS]:
        terms.append(word)
        parts = split_name(word).split()
        if len(parts) > 1:
            terms += [part for part in parts if len(part) > 1]
    return " OR ".join(f'"{term}"' for term in dict.fromkeys(terms))


def search(
    connection: sqlite3.Connection, query: str, folder: str, limit: int
) -> list[SearchResult]:
    words = query_words(query)
    if not words:
        return []

    condition, values = in_folder(folder)
    rows = connection.execute(
        "SELECT files.path, chunks.symbol, chunks.kind, start_line, end_line, "
        f"chunk_text.text, bm25(chunk_text, {COLUMN_WEIGHTS}) AS score "
        "FROM chunk_text JOIN chunks ON chunks.id = chunk_text.rowid "
        "JOIN files ON files.id = chunks.file_id "
        f"WHERE chunk_text MATCH ? AND {condition} ORDER BY score LIMIT ?",
        (build_match(words), *values, CANDIDATES),
    ).fetchall()

    wanted_names = {_plain(word) for word in words}
    wants_tests = any(re.match(r"tests?$", word, re.IGNORECASE) for word in words)

    ranked = []
    for *columns, score in rows:
        result = SearchResult(*columns)
        score = -score  # SQLite gives better matches a lower number
        if _plain(result.symbol.rpartition(".")[2]) in wanted_names:
            score *= NAME_FACTOR
        if not wants_tests and TEST_PATH.search(result.path):
            score *= TEST_FACTOR
        ranked.append((score, result))

    ranked.sort(key=lambda item: -item[0])
    return [result for _, result in ranked[:limit]]


def _plain(name: str) -> str:
    return name.replace("_", "").lower()
