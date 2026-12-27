"""Models often mean the right thing and send it in another form: a list as text, an object
where a sentence is asked for. Refusing that costs a whole new reply and gains nothing."""

import json
from typing import Annotated, Any, TypeVar

from pydantic import BeforeValidator, StringConstraints

T = TypeVar("T")


def to_line(value: Any) -> Any:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return " - ".join(str(to_line(part)) for part in value)
    return value if value is None else str(value)


def to_list(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        read = json.loads(value)
    except ValueError as e:
        if value.lstrip().startswith(("[", "{")):
            raise ValueError(f"send a list, not text. As text it is broken as well: {e}")
        read = value
    return read if isinstance(read, list) else [read] if read else []


Line = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1), BeforeValidator(to_line)
]
Rows = Annotated[list[T], BeforeValidator(to_list)]
