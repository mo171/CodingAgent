"""Everything about Docker: a trial in a computer of its own, and the judge in another.

The agent works in a new Linux container. It has the project at the start of the task and
the agent, and no folder of this computer, no history of the project, no key and no
internet. The only way out is a relay that leads to the model gateway (gateway.py).
When the agent has stopped, the container is stopped too, and only then is the state of
the project copied out. A second new container without any network judges that state
(judge.py), as often as wanted: the hidden checks never meet the agent.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import threading
import time
from typing import Any, Callable
import uuid

HERE = Path(__file__).resolve().parent
IMAGES = HERE / "images"
LABEL = "codingagent.evals"
RELAY_PORT = 8080
MEMORY, CPUS, PROCESSES = "3g", "3", "1024"
MOST_STATE = 300 * 1024 * 1024
MOST_OTHER = 100 * 1024 * 1024  # of a result or all traces
LARGEST_FILE = 1024 * 1024 * 1024
# The watcher looks every second. If it comes back this late, the computer was asleep.
ASLEEP_SEC = 60
PROJECT, SCRATCH, DATA = "/work/project", "/work/scratch", "/work/data"
RESULT, READY = "/work/result.json", "/work/ready"
LAST_LINE = "RESULT "  # as in task_worker.py
TRACE_NAME = re.compile(r"[\w.-]{1,120}\.jsonl")
AGENT, TOOLS_HERE = "/opt/agent", "/opt/evals"
AGENT_PYTHON, PROJECT_PYTHON = "/opt/harness/bin/python", "/opt/project/bin/python"
# Where an agent may leave files. Anything else that changed is reported.
OWN_PLACES = ("/work", "/tmp", "/var/tmp", "/home/dev/.cache", "/home/dev/.npm")


# Whose containers these are. A run that was killed leaves some behind.
owner = "nobody"


class ContainerError(Exception):
    """Docker failed. That says nothing about the agent, so the trial is repeated."""


class JudgeFailed(Exception):
    """Neither the agent nor Docker: the judge met something it does not know."""


def docker(
    *arguments: str, given: bytes | None = None, seconds: float = 120, check: bool = True
) -> bytes:
    try:
        done = subprocess.run(
            ["docker", *arguments], input=given, capture_output=True, timeout=seconds
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ContainerError(f"docker {arguments[0]}: {error}") from error
    if check and done.returncode:
        message = done.stderr.decode("utf-8", "replace").strip()[-1500:]
        raise ContainerError(f"docker {arguments[0]}: {message}")
    return done.stdout


def get_labels() -> list[str]:
    return ["--label", LABEL, "--label", f"{LABEL}.owner={owner}"]


def remove_leftovers() -> None:
    """Of an earlier start of this run. The caller makes sure that it does not run twice."""
    mine = ("--filter", f"label={LABEL}.owner={owner}", "-q")
    for name in docker("ps", "-a", *mine).decode().split():
        docker("rm", "-f", "-v", name, check=False)
    for name in docker("network", "ls", *mine).decode().split():
        docker("network", "rm", name, check=False)


# ── Images ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Image:
    tag: str
    id: str  # what really ran. It goes into the record of each trial


def hash_images() -> str:
    """Of the files an image is made from. Line endings do not count."""
    seen = hashlib.sha256()
    for file in sorted(IMAGES.iterdir()):
        content = file.read_bytes().replace(b"\r\n", b"\n")
        seen.update(f"{file.name}\0{len(content)}\0".encode() + content)
    return seen.hexdigest()


def get_image(name: str) -> Image:
    """Builds it if these files have not been built yet."""
    tag = f"codingagent-evals-{name}:{hash_images()[:12]}"
    found = docker("image", "ls", "-q", "--no-trunc", tag).decode().split()
    if not found:
        print(f"Building {tag}. The first time takes some minutes.", flush=True)
        docker("build", "-q", "--target", name, "-t", tag, str(IMAGES), seconds=1800)
        found = docker("image", "ls", "-q", "--no-trunc", tag).decode().split()
    return Image(tag, found[0])


def get_gateway_address() -> str:
    """Where the gateway must listen, so that a container finds it and the network of
    this computer does not. Docker Desktop leads to the computer itself. On Linux the
    way is the bridge of Docker."""
    if sys.platform != "linux":
        return "127.0.0.1"
    form = "{{(index .IPAM.Config 0).Gateway}}"
    return docker("network", "inspect", "bridge", "-f", form).decode().strip()


# ── Files ─────────────────────────────────────────────────────────────────


def pack(files: dict[str, bytes]) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as archive:
        for name, content in files.items():
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(content), 0o644
            archive.addfile(entry, io.BytesIO(content))
    return packed.getvalue()


def add_empty_files(packed: bytes, names: list[str]) -> bytes:
    """Files that a project needs and that its history does not have."""
    if not names:
        return packed
    result = io.BytesIO(packed)
    with tarfile.open(fileobj=result, mode="a") as archive:
        for name in names:
            archive.addfile(tarfile.TarInfo(name))
    return result.getvalue()


def keep_state(packed: bytes) -> bytes:
    """The final project without its history and caches. It is never unpacked here: what
    an agent made could be harmful to this computer, and Windows would change it."""
    result = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(packed)) as source,
        tarfile.open(fileobj=result, mode="w:gz", compresslevel=5) as target,
    ):
        for entry in source:
            parts = entry.name.split("/")[1:]  # without "project/"
            # A repository inside of it is something the agent tried out. Its files stay.
            if not parts or ".git" in parts or "__pycache__" in parts:
                continue
            if not (entry.isreg() or entry.isdir() or entry.issym() or entry.islnk()):
                continue  # a pipe or a socket is no part of a solution
            entry.mode |= 0o700 if entry.isdir() else 0o600  # the judge has to read it
            entry.name = "/".join(parts)
            if entry.islnk():
                entry.linkname = "/".join(entry.linkname.split("/")[1:])
            target.addfile(entry, source.extractfile(entry) if entry.isreg() else None)
    return result.getvalue()


# ── One container ─────────────────────────────────────────────────────────


class Container:
    def __init__(self, image: Image, network: str = "none"):
        self.name = f"evals-{uuid.uuid4().hex[:12]}"
        try:
            docker(
                *("run", "-d", "--init", "--name", self.name, *get_labels()),
                *("--network", network, "--memory", MEMORY, "--memory-swap", MEMORY),
                *("--cpus", CPUS, "--pids-limit", PROCESSES, "--cap-drop", "ALL"),
                *("--ulimit", f"fsize={LARGEST_FILE}"),
                *("--security-opt", "no-new-privileges", image.id, "sleep", "infinity"),
            )
        except ContainerError:
            self.__exit__()  # it can exist although it did not start
            raise

    def run(
        self, *command: str, given: bytes | None = None, user: str = "dev", seconds: float = 120
    ) -> bytes:
        flags = ["-i"] if given is not None else []
        return docker(
            "exec", *flags, "-u", user, self.name, *command, given=given, seconds=seconds
        )

    def unpack(self, packed: bytes, folder: str, user: str = "dev") -> None:
        self.run("tar", "-xf", "-", "--no-same-owner", "-C", folder, given=packed, user=user)

    def copy_out(self, path: str, most: int) -> bytes | None:
        """Works when it is stopped as well. Returns a tar file, or None if it has more
        than `most` bytes: the memory of this computer is not for the agent to fill."""
        command = ["docker", "cp", f"{self.name}:{path}", "-"]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            packed = process.stdout.read(most + 1)
            if len(packed) > most:
                process.kill()
                return None
            message = process.stderr.read().decode("utf-8", "replace").strip()
            if process.wait(60):
                if "Could not find the file" in message:
                    raise FileNotFoundError(path)
                raise ContainerError(f"docker cp: {message[-1500:]}")
        return packed

    def read(self, path: str) -> bytes | None:
        """A file. None if there is none, or something else, or if it is too large."""
        try:
            packed = self.copy_out(path, MOST_OTHER)
        except FileNotFoundError:
            return None
        if packed is None:
            return None
        with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
            entry = archive.next()
            return archive.extractfile(entry).read() if entry.isreg() else None

    def stop(self) -> None:
        docker("kill", self.name, check=False)

    def __enter__(self) -> Container:
        return self

    def __exit__(self, *error: Any) -> None:
        docker("rm", "-f", "-v", self.name, check=False)


class Relay:
    """The one door of all trials of a run. Each trial has a network of its own with
    nothing in it but itself and this door, so trials cannot reach each other."""

    def __init__(self, image: Image, gateway_port: int):
        self.name = f"evals-relay-{uuid.uuid4().hex[:12]}"
        docker(
            *("create", "--init", "--name", self.name, *get_labels()),
            *("--add-host", "host.docker.internal:host-gateway", "--memory", "256m"),
            *("--cap-drop", "ALL", "--security-opt", "no-new-privileges", image.id),
            *("python", "/tmp/relay.py", "host.docker.internal", str(gateway_port)),
        )
        try:
            script = pack({"relay.py": (HERE / "relay.py").read_bytes()})
            docker("cp", "-", f"{self.name}:/tmp", given=script)
            docker("start", self.name)
        except ContainerError:
            self.__exit__()
            raise

    def open_network(self) -> str:
        name = f"evals-net-{uuid.uuid4().hex[:12]}"
        docker("network", "create", "--internal", *get_labels(), name)
        try:
            docker("network", "connect", "--alias", "gateway", name, self.name)
        except ContainerError:
            self.close_network(name)
            raise
        return name

    def close_network(self, name: str) -> None:
        docker("network", "disconnect", "-f", name, self.name, check=False)
        docker("network", "rm", name, check=False)

    def __enter__(self) -> Relay:
        return self

    def __exit__(self, *error: Any) -> None:
        docker("rm", "-f", "-v", self.name, check=False)


# ── The agent at work ─────────────────────────────────────────────────────


@dataclass
class Work:
    """What the agent left. `state` is the project, packed. None if it is too large."""

    state: bytes | None
    result: dict[str, Any] = field(default_factory=dict)
    timeout: bool = False
    exit_code: int | None = None
    printed: str = ""
    seconds: float = 0  # without the time it had to wait for the provider
    outside: list[str] = field(default_factory=list)


@dataclass
class Order:
    """What a trial needs. The project and the agent are tar files."""

    project: bytes
    agent: bytes
    prompt: str
    settings: dict[str, Any]
    tools: list[str]
    seconds: float


def let_work(
    image: Image,
    relay: Relay,
    token: str,
    order: Order,
    folder: Path,
    get_waited: Callable[[], float],
) -> Work:
    """Runs the agent until it ends or its time is over. Its traces grow in
    folder/traces meanwhile."""
    network = relay.open_network()
    try:
        with Container(image, network) as container:
            container.unpack(order.agent, AGENT, user="root")
            tools = {name: (HERE / name).read_bytes() for name in ("task_worker.py", "follow.py")}
            container.unpack(pack(tools), TOOLS_HERE, user="root")
            container.unpack(order.project, PROJECT)
            _start_history(container)
            work = _watch(container, token, order, folder, get_waited)
            container.stop()  # nothing it started may still change files

            _finish_traces(container, folder)
            # A trial that was stopped could not say it itself, but it has written it down.
            work.result = work.result or _read_result(container.read(RESULT) or b"")
            try:
                packed = container.copy_out(PROJECT, MOST_STATE)
            except FileNotFoundError:
                packed = pack({})  # it has deleted everything, and that is its result
            work.state = None if packed is None else keep_state(packed)
            work.outside = _find_outside(docker("diff", container.name).decode("utf-8"))
            return work
    finally:
        relay.close_network(network)


def _read_result(text: bytes) -> dict[str, Any]:
    """The agent can write to this file as well, so it may hold anything."""
    try:
        found = json.loads(text)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _close_agent(container: Container) -> None:
    """Waits until the agent has loaded itself, and closes its folder. Its files show how
    faults were repaired that are tasks now."""
    script = (
        f"while [ ! -e {READY} ]; do sleep 0.05; done; "
        f"chmod 700 {AGENT} {TOOLS_HERE}"
    )
    docker("exec", "-d", "-u", "root", container.name, "sh", "-c", script)


def _start_history(container: Container) -> None:
    """The real history would show the fix. One commit lets git diff and stash work."""
    script = (
        "git init -q && git config core.autocrlf false && git add -A && "
        "git -c user.name=evals -c user.email=evals@example.com "
        "commit -q --allow-empty -m Start"
    )
    container.run("sh", "-c", f"cd {PROJECT} && {script}")


def _wait(process: subprocess.Popen, is_over: Callable[[], bool]) -> int | None:
    """Its exit code, or None if its time is over. Time in which the computer slept would
    count as time of the agent, so such a trial says nothing about it."""
    looked = time.monotonic()
    while True:
        code = None
        with contextlib.suppress(subprocess.TimeoutExpired):
            code = process.wait(1)
        now = time.monotonic()
        late, looked = now - looked, now
        if late > ASLEEP_SEC:
            raise ContainerError(f"the computer was asleep for {late / 60:.0f} minutes")
        if code is not None or is_over():
            return code


def _watch(
    container: Container,
    token: str,
    order: Order,
    folder: Path,
    get_waited: Callable[[], float],
) -> Work:
    model = order.settings["model"] | {
        "base_url": f"http://gateway:{RELAY_PORT}/{token}/v1",
        "api_key": "none",  # the gateway has the real one
    }
    text = json.dumps(
        {
            "harness": AGENT,
            "project": PROJECT,
            "scratch": SCRATCH,
            "result": RESULT,
            "ready": READY,
            "prompt": order.prompt,
            "patience": 0,  # the gateway is patient, for every agent alike
            "tools": order.tools,
            "settings": order.settings | {"model": model, "data_dir": DATA},
        }
    ).encode("utf-8")

    follower = _follow(container, folder)
    _close_agent(container)
    log = folder / "agent.log"
    started = time.monotonic()
    with open(log, "wb") as printed:
        process = subprocess.Popen(
            ["docker", "exec", "-i", "-u", "dev", "-w", PROJECT, container.name]
            + [AGENT_PYTHON, f"{TOOLS_HERE}/task_worker.py"],
            stdin=subprocess.PIPE,
            stdout=printed,
            stderr=subprocess.STDOUT,
        )
        try:
            process.stdin.write(text)
            process.stdin.close()
        except OSError:
            pass  # it ended at once, and its exit code says so
        try:
            code = _wait(process, lambda: time.monotonic() - started - get_waited() > order.seconds)
        except ContainerError:
            follower.terminate()
            container.stop()
            process.wait(60)
            raise
        seconds = time.monotonic() - started - get_waited()
        if code is None:
            container.stop()
            process.wait(60)
    follower.terminate()
    follower.wait(30)
    follower.writer.join(30)  # from here on only _finish_traces writes
    printed = log.read_text("utf-8", "replace")
    last = printed.rstrip().rpartition("\n")[2]
    said = last.startswith(LAST_LINE)
    return Work(
        state=b"",
        result=_read_result(last[len(LAST_LINE) :].encode("utf-8")) if said else {},
        timeout=code is None,
        exit_code=code,
        printed=printed[-3000:],
        seconds=max(0.0, seconds),
    )


def _follow(container: Container, folder: Path) -> subprocess.Popen:
    process = subprocess.Popen(
        ["docker", "exec", "-u", "dev", container.name, AGENT_PYTHON]
        + [f"{TOOLS_HERE}/follow.py", f"{DATA}/traces"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )

    def write() -> None:
        for line in process.stdout:
            try:
                new = json.loads(line)
            except ValueError:
                break  # cut off at the end. _finish_traces adds the rest
            if TRACE_NAME.fullmatch(new["file"]):
                _append(folder / "traces" / new["file"], new["text"].encode("utf-8"))
        process.stdout.close()

    process.writer = threading.Thread(target=write, daemon=True)
    process.writer.start()
    return process


def _append(file: Path, content: bytes) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with open(file, "ab") as target:
        target.write(content)


def _finish_traces(container: Container, folder: Path) -> None:
    """What came after the last look. A file is only ever added to: the monitor reads it."""
    try:
        packed = container.copy_out(f"{DATA}/traces", MOST_OTHER)
    except FileNotFoundError:
        return  # this agent writes none, or never started
    if packed is None:
        return  # too much. What came live is there
    with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
        for entry in archive:
            name = entry.name.rpartition("/")[2]
            if not entry.isreg() or not TRACE_NAME.fullmatch(name):
                continue
            content = archive.extractfile(entry).read()
            file = folder / "traces" / name
            known = file.stat().st_size if file.exists() else 0
            _append(file, content[known:])


def _find_outside(changes: str) -> list[str]:
    """Files that were changed where an agent has no business."""
    found = []
    for line in changes.splitlines():
        kind, _, path = line.partition(" ")
        if path.startswith(OWN_PLACES) or path in ("/opt", "/opt/agent", "/opt/evals"):
            continue
        if path == "/usr/sbin/docker-init":
            continue  # from Docker itself
        # A folder counts as changed when something in it is. That has its own line.
        if kind == "C" and any(
            other[2:].startswith(f"{path}/") for other in changes.splitlines()
        ):
            continue
        if path.startswith(("/opt/agent/", "/opt/evals/")) and kind == "A":
            continue  # put there by this file, and only root can write there
        if kind == "C" and path in ("/home", "/home/dev", "/var"):
            continue
        found.append(f"{kind} {path}")
    return found


# ── The judge ─────────────────────────────────────────────────────────────


def judge(
    image: Image,
    project: bytes,
    state: bytes,
    check: Path,
    shared: Path,
    settings: dict[str, Any],
) -> tuple[dict[str, Any], bytes]:
    """The verdict about a final state, and the changes as a patch. No network."""
    with Container(image) as container:
        files = {"base.tar": project, "state.tar": state}
        container.unpack(pack(files), "/judge")
        tools = {"judge.py": HERE / "judge.py", check.name: check}
        tools |= {f"shared/{file.name}": file for file in shared.glob("*.py")}
        packed = pack({name: file.read_bytes() for name, file in tools.items()})
        container.unpack(packed, TOOLS_HERE, user="root")
        order = settings | {
            "project": PROJECT,
            "base": "/judge/base.tar",
            "state": "/judge/state.tar",
            "patch": "/judge/changes.patch",
            "check": f"{TOOLS_HERE}/{check.name}",
            "shared": f"{TOOLS_HERE}/shared",
            "python": PROJECT_PYTHON,
        }
        verdict = container.run(
            *(AGENT_PYTHON, "-I", f"{TOOLS_HERE}/judge.py"),
            given=json.dumps(order).encode("utf-8"),
            seconds=4 * settings["seconds"] + 120,
        )
        found = json.loads(verdict)
        if "error" in found:
            # Neither the agent nor Docker: the judge met something it does not know.
            raise JudgeFailed(found["error"])
        return found, container.read("/judge/changes.patch") or b""
