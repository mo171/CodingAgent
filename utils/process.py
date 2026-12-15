import asyncio
import os
import signal
import sys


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

    await process.wait()
