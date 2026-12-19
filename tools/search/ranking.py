"""Decides which of the files that match a search are worth reading first.

A model that does not know a name guesses several: "loop|repeat|retry". Dozens of
files match, in no useful order. Here every alternative is one word of a question,
and the files are ranked with BM25, the usual formula for that:

- a rare word says more than a common one
- the tenth match in a file says less than the first
- a match in a short file says more than one in a long file
"""

from __future__ import annotations
from dataclasses import dataclass, field
import math
import re
from typing import TYPE_CHECKING

from utils.files import FileKind

if TYPE_CHECKING:
    from codeindex.parser import Symbol

# These numbers were chosen with evals/run_commits.py, on its "tuning" half.

# Where the effect of repeated matches levels off, and how much length matters.
SATURATION = 2.0
LENGTH_WEIGHT = 0.5

PATH_WEIGHT = 2.0
DEFINITION_WEIGHT = 1.0

# Only relative: in a project of nothing but YAML all files are equal again.
KIND_FACTORS = {
    FileKind.CODE: 1.0,
    FileKind.CONFIG: 0.6,
    FileKind.TEST: 0.7,
    FileKind.DOCS: 0.4,
    FileKind.DATA: 0.3,
    FileKind.GENERATED: 0.1,
    FileKind.SECRET: 0.6,
}


@dataclass
class MatchedFile:
    path: str
    kind: FileKind
    lines: list[str]
    # Line number -> which alternatives match there.
    matches: dict[int, set[int]]
    # For each alternative: the number of lines it matches.
    counts: list[int]
    symbols: list[Symbol] = field(default_factory=list)
    score: float = 0.0


def split_alternatives(pattern: str) -> list[str]:
    """Split a regular expression at "|", but only where that keeps its meaning."""
    # Flags and references to groups reach beyond one alternative.
    if re.search(r"\\[1-9]|\(\?P=|\(\?[a-zA-Z]+\)", pattern):
        return [pattern]

    parts = [""]
    depth = 0
    in_class = False
    position = 0

    while position < len(pattern):
        character = pattern[position]
        if character == "\\":
            parts[-1] += pattern[position : position + 2]
            position += 2
            continue
        if in_class:
            # "]" directly after "[" or "[^" is an ordinary character.
            if character == "]" and not re.search(r"\[\^?$", parts[-1]):
                in_class = False
        elif character == "[":
            in_class = True
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == "|" and depth == 0:
            parts.append("")
            position += 1
            continue
        parts[-1] += character
        position += 1

    if len(parts) > 1:
        return [part for part in parts if part] or [pattern]

    # One group around everything: (a|b)
    group = re.fullmatch(r"\((?:\?:)?(.*)\)", pattern, re.DOTALL)
    if group and _is_balanced(group[1]):
        inner = split_alternatives(group[1])
        if len(inner) > 1:
            return inner
    return [pattern]


def _is_balanced(text: str) -> bool:
    """False for the inside of "(a)(b)", where the outer brackets are no pair."""
    depth = 0
    for character in re.sub(r"\\.|\[\^?\]?[^\]]*\]", "", text):
        depth += {"(": 1, ")": -1}.get(character, 0)
        if depth < 0:
            return False
    return depth == 0


class Ranking:
    def __init__(
        self,
        terms: list[re.Pattern[str]],
        files: list[MatchedFile],
        searched_files: int,
        average_length: float,
    ):
        self._terms = terms
        self._average_length = max(average_length, 1)
        self.weights = [
            self._get_weight(sum(file.counts[n] > 0 for file in files), searched_files)
            for n in range(len(terms))
        ]

    @staticmethod
    def _get_weight(matching_files: int, all_files: int) -> float:
        rest = all_files - matching_files
        return math.log(1 + (rest + 0.5) / (matching_files + 0.5))

    def score(self, file: MatchedFile) -> float:
        length = sum(len(line) + 1 for line in file.lines) / self._average_length
        slowdown = SATURATION * (1 - LENGTH_WEIGHT + LENGTH_WEIGHT * length)

        score = 0.0
        for term, weight, count in zip(self._terms, self.weights, file.counts):
            score += weight * count * (SATURATION + 1) / (count + slowdown)
            if term.search(file.path):
                score += weight * PATH_WEIGHT
            if any(term.search(symbol.name) for symbol in file.symbols):
                score += weight * DEFINITION_WEIGHT
        return score * KIND_FACTORS[file.kind]
