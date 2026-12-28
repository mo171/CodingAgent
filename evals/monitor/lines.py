"""Reads files of JSON lines that somebody else is still writing."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class Lines:
    """Each whole line once, with its number. The file may appear later."""

    def __init__(self, file: Path):
        self.file = file
        self.broken = 0
        self._offset = 0
        self._number = 0

    def read(self, final: bool = False) -> list[tuple[int, dict[str, Any]]]:
        """`final`: nobody writes any more, so what is there is all there will be."""
        try:
            with open(self.file, "rb") as source:
                source.seek(self._offset)
                new = source.read()
        except FileNotFoundError:
            return []
        except OSError as error:  # Windows, while somebody replaces it
            logger.info(f"Cannot read {self.file.name} right now: {error}")
            return []
        whole = new if final else new[: new.rfind(b"\n") + 1]
        self._offset += len(whole)
        found = []
        for line in whole.split(b"\n")[: None if final else -1]:
            if final and not line.strip():
                continue
            self._number += 1
            entry = self._parse(line)
            if entry is not None:
                found.append((self._number, entry))
        return found

    def _parse(self, line: bytes) -> dict[str, Any] | None:
        if not line.strip():
            return None
        try:
            entry = json.loads(line)
            if isinstance(entry, dict):
                return entry
            problem = "no object"
        except ValueError as error:
            problem = type(error).__name__
        self.broken += 1
        logger.warning(f"{self.file.name} line {self._number} cannot be read ({problem})")
        return None


def read_json(file: Path) -> dict[str, Any] | None:
    """None if it is not there, or only half of it."""
    try:
        found = json.loads(file.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None
