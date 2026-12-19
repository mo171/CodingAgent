"""Splits names into words, so that "check loop" finds checkForLoop."""

import re

WORD = re.compile(r"\w+")
# The borders in: check|For|Loop, HTTP|Server, v|2
NAME_PARTS = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+|[^\W\d_a-zA-Z]+")

# Too common to say anything about the code.
FILLER = frozenset(
    "a an and are as at be by can code do does each every file files find for from "
    "function get has have how i if in into is it its me more not of on one or our "
    "show so that the their them then there they this to up us use used uses using "
    "was we what when where which who why will with you your calls called defined "
    "implemented handled class method".split()
)


def split_name(name: str) -> str:
    return " ".join(NAME_PARTS.findall(name))


def split_names_in_code(code: str) -> str:
    """Only names with capitals inside: the index splits at "_" by itself."""
    names = {word for word in WORD.findall(code) if re.search(r"[a-z0-9][A-Z]", word)}
    return " ".join(split_name(name) for name in sorted(names))


def query_words(query: str) -> list[str]:
    """The useful words of a question, without repetitions."""
    words = list(dict.fromkeys(WORD.findall(query)))
    return [word for word in words if word.lower() not in FILLER] or words
