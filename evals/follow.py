"""Prints every new line of the trace files of the agent, while it works.

Runs in the container of the agent, next to it. The runner outside writes the lines into
the folder of the trial, where the monitor finds them within a second or two. It only
reads: nothing here can slow the agent down or change what it does.
"""

import json
from pathlib import Path
import sys
import time


def follow(folder: Path) -> None:
    seen: dict[str, int] = {}
    while True:
        for file in sorted(folder.glob("*.jsonl")):
            start = seen.get(file.name, 0)
            with open(file, "rb") as source:
                source.seek(start)
                new = source.read()
            whole = new[: new.rfind(b"\n") + 1]
            if whole:
                seen[file.name] = start + len(whole)
                text = whole.decode("utf-8", "replace")
                print(json.dumps({"file": file.name, "text": text}), flush=True)
        time.sleep(0.5)


if __name__ == "__main__":
    follow(Path(sys.argv[1]))
