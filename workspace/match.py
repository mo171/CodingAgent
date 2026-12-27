"""Finds the text that an edit means, without ever guessing between two places."""

from __future__ import annotations
from dataclasses import dataclass
import difflib
import re

LINE_NUMBER = re.compile(r"^\s*\d+\|")


@dataclass
class Match:
    start: int
    end: int
    new: str
    note: str = ""  # how it differs from what was asked for


def find_matches(content: str, old: str, new: str) -> list[Match]:
    """Exact places first. If there are none: places that differ only in trailing
    spaces, line numbers copied from read_file, or how far each level is indented."""
    exact = _find_exact(content, old, new)
    if exact:
        return exact

    if stripped := _strip_line_numbers(old, new):
        if exact := _find_exact(content, *stripped, note="without the line numbers"):
            return exact
        old, new = stripped

    return _find_loose(content, old, new)


def _find_exact(content: str, old: str, new: str, note: str = "") -> list[Match]:
    matches = []
    start = content.find(old)
    while start >= 0:
        matches.append(Match(start, start + len(old), new, note))
        start = content.find(old, start + len(old))
    return matches


def _strip_line_numbers(old: str, new: str) -> tuple[str, str] | None:
    lines = old.split("\n")
    if not all(LINE_NUMBER.match(line) for line in lines if line.strip()):
        return None
    new_lines = new.split("\n")
    if all(LINE_NUMBER.match(line) for line in new_lines if line.strip()):
        new_lines = [LINE_NUMBER.sub("", line) for line in new_lines]
    return "\n".join(LINE_NUMBER.sub("", line) for line in lines), "\n".join(new_lines)


def _find_loose(content: str, old: str, new: str) -> list[Match]:
    # Whole lines only. The line break at the end belongs to both or to neither.
    ends = old.endswith("\n")
    old_lines = (old[:-1] if ends else old).split("\n")
    lines = content.split("\n")
    if not any(line.strip() for line in old_lines):
        return []

    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)

    matches = []
    for first in range(len(lines) - len(old_lines) + 1):
        found = lines[first : first + len(old_lines)]
        levels = _compare_levels(old_lines, found)
        if levels is None:
            continue
        indented = _indent(new, levels)
        if indented is None:
            return []  # not the next place instead: this one may be meant
        last = first + len(old_lines)
        end = starts[last] if ends else starts[last] - 1
        end = min(end, len(content))
        same = all(asked == real for asked, real in levels.items())
        note = "apart from trailing spaces" if same else "with other indentation"
        matches.append(Match(starts[first], end, indented, note))
    return matches


def _split(line: str) -> tuple[str, str]:
    """The indentation, and the text without spaces around it."""
    text = line.strip()
    return line[: len(line) - len(line.lstrip())] if text else "", text


def _compare_levels(old: list[str], found: list[str]) -> dict[str, str] | None:
    """Which indentation in the file each one in `old` stands for. None if the text is
    another one, or if the two do not have the same levels."""
    levels: dict[str, str] = {}
    for old_line, line in zip(old, found):
        asked, old_text = _split(old_line)
        real, text = _split(line)
        if old_text != text:
            return None
        if text and levels.setdefault(asked, real) != real:
            return None
    real = [levels[asked] for asked in sorted(levels, key=len)]
    if any(len(one) >= len(next_one) for one, next_one in zip(real, real[1:])):
        return None
    return levels


def _indent(text: str, levels: dict[str, str]) -> str | None:
    """The new text with the indentation of the file, or None if that is not clear."""
    lines = []
    for line in text.split("\n"):
        asked, _ = _split(line)
        real = _find_level(asked, levels) if line.strip() else asked
        if real is None:
            return None
        lines.append(real + line[len(asked) :])
    return "\n".join(lines)


def _find_level(asked: str, levels: dict[str, str]) -> str | None:
    if asked in levels:
        return levels[asked]
    # A level that the old text does not have. The others show the rule: so many more or
    # fewer characters each, or so many for one. If both are possible, nobody knows.
    known = {old: real for old, real in levels.items() if old or real}
    if not known:
        return asked  # nothing but lines that are not indented, in both
    if any(not real and len(asked) <= len(old) for old, real in levels.items()):
        return ""  # what is less than nothing
    if not asked or len(set("".join([asked, *known]))) > 1:
        return None
    characters = set("".join(known.values()))
    if len(characters) != 1:
        return None
    [character] = characters

    lengths = set()
    more = {len(real) - len(old) for old, real in known.items()}
    if len(more) == 1 and character == asked[0]:
        lengths.add(len(asked) + more.pop())
    if "" in levels or character != asked[0]:
        for_one = {len(real) / len(old) if old else 0 for old, real in known.items()}
        length = len(asked) * for_one.pop()
        if not for_one and length == int(length):
            lengths.add(int(length))
    if len(lengths) != 1 or min(lengths) <= 0:
        return None
    return character * lengths.pop()


def show_difference(content: str, old: str, most: int = 3) -> str | None:
    """The lines of `old` that the file does not have, each with the line it probably
    means. None if there is nothing useful to say."""
    lines = [line.strip() for line in content.split("\n")]
    known = set(lines)
    wrong = [line.strip() for line in old.split("\n") if line.strip() not in known]
    shown = []
    for line in wrong[:most]:
        if similar := difflib.get_close_matches(line, known, 1, 0.75):
            shown.append(f"yours: {line[:300]}\nfile:  {similar[0][:300]}")
    return "\n".join(shown) or None


def show_nearest(content: str, old: str, extra_lines: int = 2) -> str | None:
    """The real lines that look most like `old`, with their numbers."""
    wanted = {line.strip() for line in old.split("\n") if line.strip()}
    lines = content.split("\n")
    size = max(1, len(old.strip("\n").split("\n")))
    hits = [line.strip() in wanted for line in lines]
    if not any(hits):
        # Not one whole line is right. Look for the most telling words.
        words = sorted(set(re.findall(r"\w{4,}", old)), key=len, reverse=True)[:5]
        hits = [any(word in line for word in words) for line in lines]
        if not any(hits):
            return None

    score = best_score = sum(hits[:size])
    best = 0
    for first in range(1, max(1, len(lines) - size + 1)):
        score += hits[first + size - 1] - hits[first - 1]
        if score > best_score:
            best, best_score = first, score

    start = max(0, best - extra_lines)
    end = min(len(lines), best + min(size, 40) + extra_lines)
    return "\n".join(f"{n + 1:6}|{lines[n]}" for n in range(start, end))
