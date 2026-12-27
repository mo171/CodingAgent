"""Commands that go on while the agent works. `workspace/command.py` starts them.

The model asks for what is new, and hears by itself when one ends: a server that crashed
would otherwise be noticed only much later, by its effects.
"""

from __future__ import annotations
import asyncio
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from workspace.command import Left, Running, start_command

MAX_RUNNING = 8
# A server says soon that it is ready, or that it cannot start.
FIRST_OUTPUT_SEC = 3.0
QUIET_SEC = 0.5
STEP_SEC = 0.05


@dataclass(frozen=True)
class News:
    """What one command did since the last look."""

    id: str
    command: str
    output: str
    exit_code: int | None  # None while it runs, and if it was stopped
    running: bool
    stopped: bool = False
    found: bool = True  # is the text there that was waited for?

    def describe(self) -> str:
        if self.stopped:
            return f"{self.id} was stopped"
        if self.running:
            return f"{self.id} still runs"
        if self.exit_code is None:
            return f"{self.id} ended"
        return f"{self.id} ended with exit code {self.exit_code}"


class _Command:
    def __init__(self, id: str, command: str, running: Running, first_fact: int):
        self.id = id
        self.command = command
        self.process = running
        self.first_fact = first_fact  # what happened before it began, in workspace.facts
        self.stopped = False
        self.told = False  # does the model know that it ended?
        self.noted = False  # is it in workspace.facts?


class BackgroundCommands:
    def __init__(self) -> None:
        self._commands: dict[str, _Command] = {}

    @property
    def running(self) -> list[_Command]:
        return [c for c in self._commands.values() if c.process.is_running]

    def get(self, id: str) -> _Command:
        """Raises ValueError with what there is instead."""
        if command := self._commands.get(id):
            return command
        there = ", ".join(self._commands) or "none"
        raise ValueError(f"There is no background command {id}. There are: {there}")

    async def start(
        self, command: str, cwd: Path, env: dict[str, str], pipefail: bool, first_fact: int
    ) -> _Command:
        if len(self.running) >= MAX_RUNNING:
            ids = ", ".join(c.id for c in self.running)
            raise ValueError(f"{MAX_RUNNING} commands run already: {ids}. Stop one first")
        process = await start_command(command, cwd, env, pipefail)
        started = self._add(command, process, first_fact)
        try:
            await self._wait_for_first_output(started)
        except asyncio.CancelledError:
            # The model will never know its id.
            await self.stop(started)
            raise
        return started

    def _add(self, command: str, process: Running, first_fact: int) -> _Command:
        id = f"bg{len(self._commands) + 1}"
        self._commands[id] = _Command(id, command, process, first_fact)
        return self._commands[id]

    def adopt(self, command: str, left: Left) -> str:
        """Something that a normal command left running. Returns its id."""
        left.end_with_us()
        adopted = self._add(command, left, 0)
        # How the command ended is known already, and what follows says nothing new.
        adopted.told = adopted.noted = True
        return adopted.id

    async def _wait_for_first_output(self, command: _Command) -> None:
        end = monotonic() + FIRST_OUTPUT_SEC
        size, changed = 0, monotonic()
        while command.process.is_running and monotonic() < end:
            await asyncio.sleep(STEP_SEC)
            if command.process.size != size:
                size, changed = command.process.size, monotonic()
            elif size and monotonic() - changed > QUIET_SEC:
                return

    async def look(self, command: _Command, wait_for: str | None, timeout: float) -> News:
        """What is new, as soon as there is something. With `wait_for`, as soon as that
        text was printed. Never later than the end of the command, or the timeout."""
        process = command.process
        found = wait_for is None
        end, size = monotonic() + timeout, -1
        while True:
            if wait_for is None:
                if process.has_new:
                    break
            elif process.size != size:
                size = process.size
                if found := process.contains(wait_for):
                    break
            if not process.is_running or monotonic() >= end:
                break
            await asyncio.sleep(STEP_SEC)
        if not process.is_running:
            await process.wait_for_rest()
            found = found or process.contains(wait_for)
        # It may have been shown before: then what is new does not contain it.
        output = process.read_new()
        if wait_for and found and wait_for not in output:
            output = f"{process.find_line(wait_for)} [printed before]\n{output}"
        return self._report(command, output, found)

    async def stop(self, command: _Command) -> News:
        if command.process.is_running:
            command.stopped = True
            await command.process.stop()
        return self._report(command, command.process.read_new(), True)

    def _report(self, command: _Command, output: str, found: bool) -> News:
        running = command.process.is_running
        command.told = command.told or not running
        code = None if command.stopped else command.process.exit_code
        return News(command.id, command.command, output, code, running, command.stopped, found)

    async def take_ended(self) -> list[News]:
        """Those that ended and nobody has said so yet."""
        ended = [
            c for c in self._commands.values() if not c.told and not c.process.is_running
        ]
        for command in ended:
            await command.process.wait_for_rest()
        return [self._report(c, c.process.read_new(), True) for c in ended]

    async def stop_all(self) -> None:
        await asyncio.gather(*(self.stop(command) for command in self.running))
        for command in self._commands.values():
            await command.process.close()
            command.told = True
