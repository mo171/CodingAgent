"""Finds the text that an edit means, without ever guessing between two places."""

from __future__ import annotations
from dataclasses import dataclass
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
    spaces, line numbers copied from read_file, or one indentation for all lines."""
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
        shift = _get_shift(old_lines, found)
        if shift is None:
            continue
        shifted = _shift(new, *shift)
        if shifted is None:
            continue
        last = first + len(old_lines)
        end = starts[last] if ends else starts[last] - 1
        end = min(end, len(content))
        note = "with other indentation" if any(shift) else "apart from trailing spaces"
        matches.append(Match(starts[first], end, shifted, note))
    return matches


def _get_shift(old: list[str], found: list[str]) -> tuple[str, str] | None:
    """What to remove from and add to the start of every line, or None if the lines
    differ in anything else."""
    shift = None
    for old_line, line in zip(old, found):
        old_line, line = old_line.rstrip(), line.rstrip()
        if not old_line or not line:
            if old_line != line:
                return None
            continue
        if shift is None:
            old_indent = old_line[: len(old_line) - len(old_line.lstrip())]
            indent = line[: len(line) - len(line.lstrip())]
            if indent.endswith(old_indent):
                shift = "", indent[: len(indent) - len(old_indent)]
            elif old_indent.endswith(indent):
                shift = old_indent[: len(old_indent) - len(indent)], ""
            else:
                return None
        remove, add = shift
        if not old_line.startswith(remove) or add + old_line[len(remove) :] != line:
            return None
    return shift


def _shift(text: str, remove: str, add: str) -> str | None:
    lines = text.split("\n")
    if any(line.strip() and not line.startswith(remove) for line in lines):
        return None
    return "\n".join(
        add + line[len(remove) :] if line.strip() else line for line in lines
    )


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
