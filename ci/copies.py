"""Copy-paste: the same statements at two places. A fix would reach only one of them.

    python -m ci.copies              compare with ci/numbers.json
    python -m ci.copies --update     after removing one
    python -m ci.copies --all        every copied block, also the known ones

    --renamed    also blocks that differ only in names and values. Only to look at

A block is SIZE or more statements in a row, with those inside them. They are compared by
their syntax tree with all names, so spaces and comments do not matter. Tests may repeat themselves and are left out.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
import sys

from ci.files import ROOT, list_files
from ci.numbers import judge

SIZE = 4
LEFT_OUT = ("tests/", "scripts/", "evals/tasks/", ".ai-agent/", ".claude/")


@dataclass(frozen=True, order=True)
class Place:
    file: str
    first: int
    last: int

    def __str__(self) -> str:
        return f"{self.file}:{self.first}-{self.last}"


@dataclass(frozen=True)
class Statement:
    code: str
    size: int  # with the statements inside
    first: int
    last: int


Start = tuple[int, int]  # the number of a body, and of a statement in it


def get_bodies(source: str, renamed: bool = False) -> list[list[Statement]]:
    """Each list of statements that belong together: a function, a branch, a loop."""
    return [
        [_read(statement, renamed) for statement in body]
        for node in ast.walk(ast.parse(source))
        for name in ("body", "orelse", "finalbody")
        if isinstance(body := getattr(node, name, None), list) and body
    ]


def _read(node: ast.stmt, renamed: bool) -> Statement:
    decorators = getattr(node, "decorator_list", [])
    first = min([node.lineno, *(d.lineno for d in decorators)])
    size = sum(isinstance(inner, ast.stmt) for inner in ast.walk(node))
    code = ast.dump(node)
    if renamed:
        code = ast.dump(_forget_names(ast.parse(ast.unparse(node))))
    return Statement(code, size, first, node.end_lineno or first)


def _forget_names(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        for field in ("id", "attr", "arg", "name"):
            if isinstance(getattr(node, field, None), str):
                setattr(node, field, "_")
        if isinstance(node, ast.Constant):
            node.value = type(node.value).__name__
    return tree


def _is_import(statement: Statement) -> bool:
    return statement.code.startswith(("Import(", "ImportFrom("))


def _get_windows(body: list[Statement]) -> Iterator[tuple[int, tuple[str, ...]]]:
    """From every statement on, as few as make a block. Imports have to be repeated."""
    for start in range(len(body)):
        size, codes = 0, []
        for statement in body[start:]:
            size += 0 if _is_import(statement) else statement.size
            codes.append(statement.code)
            if size >= SIZE:
                yield start, tuple(codes)
                break


def find_copies(sources: dict[str, str], renamed: bool = False) -> list[list[Place]]:
    """Every copied block as long as it goes, with all its places."""
    bodies = [
        (file, body)
        for file, source in sources.items()
        for body in get_bodies(source, renamed)
    ]
    seen: dict[tuple[str, ...], list[Start]] = defaultdict(list)
    for number, (_, body) in enumerate(bodies):
        for start, codes in _get_windows(body):
            seen[codes].append((number, start))

    blocks = set()
    for codes, starts in seen.items():
        if len(starts) < 2:
            continue
        shift, count = _grow([(bodies[n][1], start) for n, start in starts], len(codes))
        block = [
            Place(
                bodies[number][0],
                bodies[number][1][start - shift].first,
                bodies[number][1][start + count - 1].last,
            )
            for number, start in starts
        ]
        blocks.add(tuple(sorted(block)))
    return [list(b) for b in sorted(blocks) if not any(_is_inside(b, o) for o in blocks)]


def _grow(starts: list[tuple[list[Statement], int]], count: int) -> tuple[int, int]:
    """How many statements before the start, and from it on, are equal at all places."""

    def agree(offset: int) -> bool:
        if any(not 0 <= start + offset < len(body) for body, start in starts):
            return False
        return len({body[start + offset].code for body, start in starts}) == 1

    shift = 0
    while agree(-shift - 1):
        shift += 1
    while agree(count):
        count += 1
    return shift, count


def _is_inside(block: tuple[Place, ...], other: tuple[Place, ...]) -> bool:
    """The body of a copied function is not a second copy."""
    return block != other and len(block) == len(other) and all(
        a.file == b.file and b.first <= a.first and a.last <= b.last
        for a, b in zip(block, other, strict=True)
    )


def check(
    copies: list[list[Place]], update: bool = False, **where
) -> tuple[bool, list[str]]:
    """Counted per file: how many copied blocks stand in it. So one more copy is one more
    in its file, wherever the others are, and one that is gone is one less."""
    counts: dict[str, int] = defaultdict(int)
    places: dict[str, list[str]] = defaultdict(list)
    for block in copies:
        for place in block:
            counts[place.file] += 1
        for file in {place.file for place in block}:
            places[file].append("the same: " + ", ".join(map(str, block)))
    return judge("copies", counts, places, update, **where)


def read_sources() -> dict[str, str]:
    names = [name for name in list_files("*.py") if not name.startswith(LEFT_OUT)]
    return {name: (ROOT / name).read_text("utf-8-sig") for name in names}


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--renamed", action="store_true")
    options = parser.parse_args()
    copies = find_copies(read_sources(), options.renamed)
    if options.all or options.renamed:
        for block in copies:
            print(", ".join(map(str, block)))
    if options.renamed:
        return
    good, lines = check(copies, options.update)
    print("\n".join(lines))
    print(f"{len(copies)} blocks of {SIZE} or more statements stand at several places")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
