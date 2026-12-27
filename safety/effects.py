from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Effects:
    """What a tool call will do. Every tool says it itself, before it runs."""

    reads: tuple[Path, ...] = ()
    writes: tuple[Path, ...] = ()
    replaces: bool = False  # writes over everything a file had
    command: str | None = None
    network: bool = False
    # The tool did not say. Never the same as harmless.
    unknown: bool = False
    # The user trusts it, but nobody can see what it does.
    opaque: bool = False
    # Must not overlap with other calls, for example because it asks questions itself.
    alone: bool = False

    @property
    def may_change(self) -> bool:
        return bool(self.writes or self.command or self.unknown or self.opaque)

    @property
    def only_reads(self) -> bool:
        """Such calls cannot disturb each other, so they may run together."""
        return not (self.writes or self.command or self.unknown or self.alone)


UNKNOWN = Effects(unknown=True)
