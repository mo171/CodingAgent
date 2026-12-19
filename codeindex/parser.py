"""Turns one source file into symbols and searchable pieces. No files, no database."""

from dataclasses import dataclass, field
import re

from tree_sitter import Node, Parser, QueryCursor

from codeindex.languages import CONTAINERS, language_of, load_grammar

MAX_CHUNK_CHARS = 3_000
MAX_SIGNATURE_CHARS = 200
PLAIN_CHUNK_LINES = 50

# These belong to the definition they wrap: decorators, "export", "template <...>".
WRAPPERS = {
    "decorated_definition",
    "export_statement",
    "lexical_declaration",
    "template_declaration",
    "type_declaration",
    "variable_declaration",
}


@dataclass
class Symbol:
    name: str
    qualified_name: str
    kind: str
    signature: str
    start_line: int  # counted from 1, and end_line is included
    end_line: int


@dataclass
class Chunk:
    symbol: str  # qualified name, or "" for code outside any definition
    kind: str
    start_line: int
    end_line: int
    text: str


@dataclass
class ParsedFile:
    symbols: list[Symbol] = field(default_factory=list)
    chunks: list[Chunk] = field(default_factory=list)


@dataclass
class _Definition:
    symbol: Symbol
    node: Node
    parent: "_Definition | None"
    first_line: int  # including the comments above

    @property
    def is_container(self) -> bool:
        return self.symbol.kind in CONTAINERS


def parse_code(path: str, source: bytes) -> ParsedFile:
    text = source.decode("utf-8", errors="replace")
    # Count lines as the parser does: only "\n" ends one.
    lines = [line.rstrip("\r") for line in text.split("\n")]

    language = language_of(path)
    grammar = load_grammar(language) if language else None
    if grammar is None:
        return ParsedFile(chunks=_chunk_plain_lines(lines))

    tree = Parser(grammar[0]).parse(text.encode("utf-8"))
    definitions = _find_definitions(QueryCursor(grammar[1]), tree.root_node)

    return ParsedFile(
        symbols=[definition.symbol for definition in definitions],
        chunks=_chunk_definitions(definitions, lines),
    )


def _find_definitions(cursor: QueryCursor, root: Node) -> list[_Definition]:
    found = [
        (node, kind) for kind, nodes in cursor.captures(root).items() for node in nodes
    ]
    # Outer definitions first, so that the parent is always known already.
    found.sort(key=lambda item: (item[0].start_byte, -item[0].end_byte))

    definitions: list[_Definition] = []
    open_definitions: list[_Definition] = []

    for node, kind in found:
        name = _get_name(node)
        if not name:
            continue

        while open_definitions and open_definitions[-1].node.end_byte <= node.start_byte:
            open_definitions.pop()
        parent = open_definitions[-1] if open_definitions else None

        owner = [parent.symbol.qualified_name] if parent else []
        owner += _get_receiver(node)
        # "zoo::Dog::bark" in C++ is the method bark of zoo.Dog.
        *scope, name = re.split(r"::|\\", name)
        owner += [part for part in scope if part]

        if kind == "function" and (
            _get_receiver(node)
            or scope
            or (parent and parent.is_container and parent.symbol.kind != "module")
        ):
            kind = "method"

        outer = _get_outer_node(node)
        definition = _Definition(
            symbol=Symbol(
                name=name,
                qualified_name=".".join([*owner, name]),
                kind=kind,
                signature=_get_signature(node),
                start_line=outer.start_point[0] + 1,
                end_line=outer.end_point[0] + 1,
            ),
            node=node,
            parent=parent,
            first_line=_get_first_comment_line(outer),
        )
        definitions.append(definition)
        open_definitions.append(definition)

    return definitions


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", errors="replace")


def _get_name(node: Node) -> str | None:
    name = node.child_by_field_name("name") or node.child_by_field_name("property")
    if name is None and node.type == "impl_item":
        name = node.child_by_field_name("type")
    if name is None:
        # In C the name is at the bottom: int (*f)(int) -> pointer -> function -> f
        name = node.child_by_field_name("declarator")
        while name is not None:
            inner = name.child_by_field_name("declarator")
            if inner is None and name.type == "reference_declarator":
                inner = name.named_children[-1] if name.named_children else None
            if inner is None:
                break
            name = inner
    if name is None:
        return None

    # Generic parameters are not part of the name: Box<T> is Box.
    return re.split(r"[<\[(]", _text(name))[0].strip() or _text(name).strip()


def _get_receiver(node: Node) -> list[str]:
    """In Go, "func (d *Dog) Run()" is written outside Dog but belongs to it."""
    receiver = node.child_by_field_name("receiver")
    if receiver is None:
        return []
    match = re.search(r"(\w+)\s*(\[.*\])?\s*\)$", _text(receiver))
    return [match.group(1)] if match else []


def _get_outer_node(node: Node) -> Node:
    while node.parent is not None and node.parent.type in WRAPPERS:
        # "const a = ..., b = ..." does not belong to only one of them.
        siblings = [
            child
            for child in node.parent.named_children
            if child.type == node.type and child.id != node.id
        ]
        if siblings:
            break
        node = node.parent
    return node


def _get_first_comment_line(node: Node) -> int:
    first_line = node.start_point[0] + 1
    comment = node.prev_sibling
    while (
        comment is not None
        and "comment" in comment.type
        # A line comment may include its line break, and then ends on the next line.
        and comment.end_point[0] + (comment.end_point[1] > 0) >= first_line - 1
        # "x = 1  # note" is about x.
        and (
            comment.prev_sibling is None
            or comment.prev_sibling.end_point[0] < comment.start_point[0]
            or "comment" in comment.prev_sibling.type
        )
    ):
        first_line = comment.start_point[0] + 1
        comment = comment.prev_sibling
    return first_line


def _get_body(node: Node) -> Node | None:
    value = node.child_by_field_name("value")  # const f = () => { ... }
    if value is not None and node.type in {
        "variable_declarator",
        "field_definition",
        "public_field_definition",
    }:
        node = value
    body = node.child_by_field_name("body")
    if body is None and node.type == "type_spec":  # Go: type Dog struct { ... }
        body = node.child_by_field_name("type")
    if body is None:  # Kotlin does not name this part
        body = next((c for c in node.named_children if c.type.endswith("_body")), None)
    return body


def _get_signature(node: Node) -> str:
    end = node.end_byte
    body = _get_body(node)
    if body is not None:
        end = body.start_byte
        # In Python, a comment on the first line of a function comes before its body.
        comments = [c.start_byte for c in node.children if "comment" in c.type]
        end = min([end, *comments])

    code = (node.text or b"")[: end - node.start_byte]
    text = code.decode("utf-8", errors="replace")
    text = " ".join(text.split()).rstrip(" {:=")
    if len(text) > MAX_SIGNATURE_CHARS:
        text = text[:MAX_SIGNATURE_CHARS] + "..."
    return text


def _chunk_definitions(definitions: list[_Definition], lines: list[str]) -> list[Chunk]:
    chunks: list[Chunk] = []
    covered = [False] * (len(lines) + 2)

    # Inner definitions first: what they cover is left out of the class around them.
    for definition in reversed(definitions):
        symbol = definition.symbol
        outer_function = _is_inside_function(definition)
        one_line_member = (
            definition.parent is not None and symbol.start_line == symbol.end_line
        )
        if outer_function or one_line_member:
            continue  # part of the chunk of what surrounds it

        first, last = definition.first_line, symbol.end_line
        if definition.is_container:
            text = _outline_container(definition, definitions, lines, covered)
            parts = [(first, last, text[:MAX_CHUNK_CHARS])]
        else:
            parts = _split_long(first, last, lines, _get_statement_lines(definition))

        for start, end, text in parts:
            if text.strip():
                chunks.append(
                    Chunk(symbol.qualified_name, symbol.kind, start, end, text)
                )
        covered[first : last + 1] = [True] * (last + 1 - first)

    start = None
    for number in range(1, len(lines) + 2):
        is_free = number <= len(lines) and not covered[number]
        if is_free and start is None:
            start = number
        elif not is_free and start is not None:
            chunks += _chunk_loose_lines(start, number - 1, lines)
            start = None

    return sorted(chunks, key=lambda chunk: (chunk.start_line, -chunk.end_line))


def _is_inside_function(definition: _Definition) -> bool:
    parent = definition.parent
    while parent is not None:
        if not parent.is_container:
            return True
        parent = parent.parent
    return False


def _outline_container(
    container: _Definition,
    definitions: list[_Definition],
    lines: list[str],
    covered: list[bool],
) -> str:
    """The lines of a class, with only the signature of what has its own chunk."""
    members = {
        member.symbol.start_line: member.symbol.signature
        for member in definitions
        if member.parent is container
    }
    shown = []
    for number in range(container.first_line, container.symbol.end_line + 1):
        if not covered[number]:
            shown.append(lines[number - 1])
        elif number in members:
            shown.append(f"    {members[number]} ...")
    return "\n".join(shown)


def _get_statement_lines(definition: _Definition) -> set[int]:
    body = _get_body(definition.node)
    if body is None:
        return set()
    if len(body.named_children) == 1:  # Kotlin wraps the block once more
        inner = body.named_children[0]
        if inner.type in {"block", "statements"}:
            body = inner
    return {child.start_point[0] + 1 for child in body.named_children}


def _split_long(
    first: int, last: int, lines: list[str], statement_lines: set[int]
) -> list[tuple[int, int, str]]:
    """Cut before a statement if possible, otherwise between any two lines."""
    parts = []
    start = first

    while start <= last:
        end, size, best_cut = start, len(lines[start - 1]), None
        while end < last and size + 1 + len(lines[end]) <= MAX_CHUNK_CHARS:
            end += 1
            size += 1 + len(lines[end - 1])
            if end + 1 in statement_lines:
                best_cut = end
        if end < last and best_cut is not None:
            end = best_cut

        # One endless line is cut short: nobody can read it anyway.
        text = "\n".join(lines[start - 1 : end])[:MAX_CHUNK_CHARS]
        parts.append((start, end, text))
        start = end + 1

    return parts


def _chunk_loose_lines(first: int, last: int, lines: list[str]) -> list[Chunk]:
    def is_useful(number: int) -> bool:
        return any(character.isalnum() for character in lines[number - 1])

    while first <= last and not is_useful(first):
        first += 1
    while last >= first and not is_useful(last):
        last -= 1
    return [
        Chunk("", "code", start, end, text)
        for start, end, text in _split_long(first, last, lines, set())
    ]


def _chunk_plain_lines(lines: list[str]) -> list[Chunk]:
    chunks = []
    for first in range(1, len(lines) + 1, PLAIN_CHUNK_LINES):
        last = min(first + PLAIN_CHUNK_LINES - 1, len(lines))
        chunks += _chunk_loose_lines(first, last, lines)
    return chunks
