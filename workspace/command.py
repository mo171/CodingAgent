"""Starts commands. The only place that does, for tools and hooks alike."""

from __future__ import annotations
import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import signal
import sys

# The most that is kept of each stream. A command can print without end.
MAX_CAPTURED_BYTES = 5_000_000
# After a command has ended, something it started may hold its output open.
WAIT_FOR_OUTPUT_SEC = 1.0


@dataclass(frozen=True)
class Shell:
    """The shell that runs commands, and what one must know to write for it."""

    name: str
    rules: str


def get_shell() -> Shell:
    common = (
        "Each command starts in the working directory: `cd` does not last. Nothing can "
        "be typed in, so use options such as `--yes` or `--no-pager`."
    )
    if sys.platform == "win32":
        return Shell(
            "cmd.exe",
            "Join commands with `&&`. Only double quotes group words, single quotes do "
            "not. Write for the Windows Command Prompt: no Unix tools, and cmdlets such "
            'as Get-ChildItem only as `powershell -NoProfile -Command "..."`. ' + common,
        )
    return Shell(_find_posix_shell(), common)


def _find_posix_shell() -> str:
    return "/bin/bash" if os.path.exists("/bin/bash") else shutil.which("bash") or "/bin/sh"


@dataclass
class CommandResult:
    stdout: str
    stderr: str
    exit_code: int | None  # None if it was stopped
    timed_out: bool = False
    # Something it started still runs and holds the output open.
    left_running: bool = False


class _Capture:
    """Keeps the start and the end of a stream."""

    def __init__(self) -> None:
        self._head = bytearray()
        self._tail = bytearray()
        self._lost = 0

    def add(self, data: bytes) -> None:
        room = MAX_CAPTURED_BYTES // 2 - len(self._head)
        if room > 0:
            self._head += data[:room]
            data = data[room:]
        self._tail += data
        # Not on every read: moving the bytes takes time.
        if len(self._tail) > MAX_CAPTURED_BYTES:
            self._cut()

    def _cut(self) -> None:
        extra = len(self._tail) - MAX_CAPTURED_BYTES // 2
        if extra > 0:
            del self._tail[:extra]
            self._lost += extra

    def text(self) -> str:
        self._cut()
        note = f"\n... [{self._lost:,} bytes left out] ...\n" if self._lost else ""
        head = self._head.decode("utf-8", errors="replace")
        return head + note + self._tail.decode("utf-8", errors="replace")


async def run_command(
    command: str,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    stdin: str | None = None,
) -> CommandResult:
    """Run a command to its end, or until the timeout. What it printed is kept either
    way. If the caller is cancelled, the command is stopped too."""
    options = {
        "stdin": asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "cwd": cwd,
        "env": env,
        "start_new_session": True,
    }
    if sys.platform == "win32":
        # cmd.exe must receive the command as it was written. Passing a list of
        # arguments would escape the double quotes in a way it cannot read.
        process = await asyncio.create_subprocess_shell(command, **options)
    else:
        process = await asyncio.create_subprocess_exec(
            get_shell().name, "-c", command, **options
        )

    stdout, stderr = _Capture(), _Capture()
    readers = [
        asyncio.create_task(_read(process.stdout, stdout)),
        asyncio.create_task(_read(process.stderr, stderr)),
    ]
    timed_out = left_running = False
    try:
        try:
            await asyncio.wait_for(_feed_and_wait(process, stdin), timeout)
        except asyncio.TimeoutError:
            timed_out = True
            await kill_process_tree(process)
        _, unfinished = await asyncio.wait(readers, timeout=WAIT_FOR_OUTPUT_SEC)
        left_running = bool(unfinished) and not timed_out
    except asyncio.CancelledError:
        # The user pressed Ctrl+C: do not leave the command running.
        await kill_process_tree(process)
        raise
    finally:
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        _close_pipes(process)

    return CommandResult(
        stdout.text(),
        stderr.text(),
        None if timed_out else process.returncode,
        timed_out,
        left_running,
    )


async def _read(stream: asyncio.StreamReader, capture: _Capture) -> None:
    while data := await stream.read(65_536):
        capture.add(data)


async def _feed_and_wait(process: asyncio.subprocess.Process, stdin: str | None) -> None:
    if stdin is not None:
        try:
            process.stdin.write(stdin.encode("utf-8"))
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # it did not want to read all of it
        process.stdin.close()
    await _wait_for_exit(process)


async def _wait_for_exit(process: asyncio.subprocess.Process) -> None:
    """`process.wait()` is not enough: in many versions of Python it also waits until
    everything the process started has closed the output, which a server never does."""
    delay = 0.001
    while process.returncode is None:
        await asyncio.sleep(delay)
        delay = min(delay * 2, 0.05)


def _close_pipes(process: asyncio.subprocess.Process) -> None:
    """Python closes them by itself only if nobody else holds the other end. There is
    no public way to do it."""
    if process.returncode is not None:
        process._transport.close()


async def kill_process_tree(process: asyncio.subprocess.Process) -> None:
    """Stop a process and everything it started.

    `process.kill()` alone would stop only the shell and leave the real command
    running. The process must have been created with `start_new_session=True`.
    """
    if process.returncode is not None:
        return

    if sys.platform == "win32":
        taskkill = await asyncio.create_subprocess_exec(
            "taskkill",
            "/F",
            "/T",
            "/PID",
            str(process.pid),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        if await taskkill.wait() != 0 and process.returncode is None:
            process.kill()
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass

    await _wait_for_exit(process)
