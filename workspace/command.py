"""Starts commands. The only place that does, for tools and hooks alike."""

from __future__ import annotations
import asyncio
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

# The most that is kept of each stream. A command can print without end.
MAX_CAPTURED_BYTES = 5_000_000
# After a command has ended, something it started may hold its output open.
WAIT_FOR_OUTPUT_SEC = 1.0


# Windows passes arguments as one text, and Git Bash loses some of the "\\" in it. So it
# reads the command from its input, which is then closed as everywhere else.
FROM_INPUT = 'IFS= read -rd "" command; exec </dev/null; eval "$command"'
# In bash, "2>nul" makes a file with a name that Windows can hardly delete.
NUL = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|(>\s*)nul\b(?![\w./\\])""", re.IGNORECASE)


@dataclass(frozen=True)
class Shell:
    """The shell that runs commands, and what one must know to write for it."""

    name: str
    rules: str
    program: str | None  # None is the one of the system
    posix: bool = True  # reads quotes, "\\" and "$" as sh does

    @property
    def can_report_pipes(self) -> bool:
        return "bash" in self.name.lower()


@lru_cache
def get_shell() -> Shell:
    common = (
        "Each command starts in the working directory: `cd` does not last. Nothing can "
        "be typed in, so use options such as `--yes` or `--no-pager`."
    )
    if sys.platform != "win32":
        program = _find_posix_shell()
        return Shell(program, common, program)
    if program := _find_git_bash():
        return Shell(
            "Git Bash (bash on Windows)",
            "Write for bash, with Unix tools. Write paths with `/`, such as `C:/x`: a "
            "`\\` outside quotes is lost. Only bash and these tools know `/tmp` and `/c/x`, so "
            "use `C:/x` inside scripts. "
            "Options of Windows programs need two slashes, such as `taskkill //F`. " + common,
            program,
        )
    return Shell(
        "cmd.exe",
        "Join commands with `&&` in one line. Only double quotes group words, single "
        "quotes do not. Write for the Windows Command Prompt: no Unix tools, and cmdlets "
        'such as Get-ChildItem only as `powershell -NoProfile -Command "..."`. ' + common,
        None,
        posix=False,
    )


def _find_git_bash() -> str | None:
    """Not the first "bash" in the path: that may be the one of a Linux system in WSL."""
    git = shutil.which("git")
    folders = list(Path(git).resolve().parents)[:3] if git else []
    for name, inner in (("ProgramFiles", "Git"), ("LOCALAPPDATA", "Programs/Git")):
        if os.environ.get(name):
            folders.append(Path(os.environ[name], inner))
    for folder in folders:
        if (folder / "bin/bash.exe").is_file() and (folder / "usr/bin/bash.exe").is_file():
            return str(folder / "bin/bash.exe")
    return None


@lru_cache
def find_tmp() -> str:
    """The folder that the shell calls /tmp. Only Git Bash has another name for it, and
    it does not follow the variables that Python looks at."""
    if sys.platform == "win32" and (program := get_shell().program):
        command = [program, "-c", "cygpath -w /tmp"]
        done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)
        if folder := done.stdout.decode("utf-8", errors="replace").strip():
            return folder
    return tempfile.gettempdir() if sys.platform == "win32" else "/tmp"


def _name_python3(env: dict[str, str]) -> str:
    """A virtual environment has a python3, but not on Windows. There the name leads to
    another Python, without the packages of the project."""
    python = shutil.which("python", path=env.get("PATH"))
    if not python or not Path(python).parent.parent.joinpath("pyvenv.cfg").is_file():
        return ""
    if Path(python).with_name("python3.exe").exists():
        return ""
    return 'python3() { python "$@"; }; export -f python3\n'


def find_problem(command: str) -> str | None:
    """Why this shell cannot run the command as it is meant."""
    if get_shell().posix or "\n" not in command.strip():
        return None
    return (
        "cmd.exe runs only the first line of a command, so nothing was run. Write the "
        "script into a file and run that, or join commands with `&&`."
    )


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
    pipefail: bool = False,
) -> CommandResult:
    """Run a command to its end, or until the timeout. What it printed is kept either
    way. If the caller is cancelled, the command is stopped too. With `pipefail`, it
    also fails if something before a pipe fails."""
    shell = get_shell()
    stdin = None
    if sys.platform == "win32" and shell.posix:
        stdin = NUL.sub(lambda m: f"{m[1]}/dev/null" if m[1] else m[0], command)
        stdin = _name_python3(env) + stdin
    options = {
        "stdin": asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "cwd": cwd,
        "env": env,
        "start_new_session": True,
    }
    if not shell.posix:
        # cmd.exe must receive the command as it was written. Passing a list of
        # arguments would escape the double quotes in a way it cannot read.
        process = await asyncio.create_subprocess_shell(command, **options)
    else:
        more = ("-o", "pipefail") if pipefail and shell.can_report_pipes else ()
        text = command if stdin is None else FROM_INPUT
        process = await asyncio.create_subprocess_exec(
            shell.program, *more, "-c", text, **options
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
