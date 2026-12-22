"""Does a file still parse?"""

from __future__ import annotations
import json
from pathlib import Path
import warnings

import tomli

from codeindex.parser import find_syntax_error


def check_syntax(name: str, text: str) -> str | None:
    """The first error, such as "line 3: '(' was never closed", or None."""
    suffix = Path(name).suffix.lower()
    try:
        if suffix in {".py", ".pyi"}:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                compile(text, name, "exec", dont_inherit=True)
        elif suffix == ".json":
            json.loads(text)
        elif suffix == ".toml":
            tomli.loads(text)
        else:
            line = find_syntax_error(name, text)
            return f"line {line}" if line else None
    except SyntaxError as e:
        return f"line {e.lineno}: {e.msg}"
    except json.JSONDecodeError as e:
        return f"line {e.lineno}: {e.msg}"
    except (ValueError, RecursionError, MemoryError) as e:
        return str(e) or type(e).__name__
    return None


def find_new_error(name: str, old: str | None, new: str) -> str | None:
    """An error that was not there before. What never parsed (templates, newer syntax
    than this Python knows) says nothing about the change."""
    error = check_syntax(name, new)
    if error and old is not None and check_syntax(name, old):
        return None
    return error
