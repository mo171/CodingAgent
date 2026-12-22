from datetime import datetime
import json
import logging
import os
from pathlib import Path
from typing import Any

from config.config import Config
from config.loader import get_data_dir

logger = logging.getLogger(__name__)

KEPT_FILES = 50


class Trace:
    """Writes down what happened in a session, one JSON object per line.

    With it a failed run can be explained afterwards. The file holds the conversation,
    so it stays in the data folder like saved sessions. The API key is never written.
    """

    def __init__(self, config: Config, session_id: str):
        self._enabled = config.trace
        self._key = json.dumps(config.api_key or "")[1:-1]
        started = datetime.now().strftime("%Y%m%d_%H%M%S")
        folder = get_data_dir(config) / "traces"
        self._file: Path = folder / f"{started}_{session_id[:8]}.jsonl"

    def write(self, event: str, **details: Any) -> None:
        if not self._enabled:
            return

        time = datetime.now().isoformat(timespec="milliseconds")
        line = json.dumps({"time": time, "event": event, **details}, default=str)
        if self._key:
            line = line.replace(self._key, "[API key]")

        try:
            is_new = not self._file.exists()
            if is_new:
                self._file.parent.mkdir(parents=True, exist_ok=True)
            with open(self._file, "a", encoding="utf-8") as fp:
                fp.write(line + "\n")
            if is_new:
                os.chmod(self._file, 0o600)
                self._remove_old()
        except OSError as e:
            # A trace is a help, never a reason to stop working.
            self._enabled = False
            logger.warning(f"Cannot write the trace {self._file}: {e}")

    def _remove_old(self) -> None:
        # The names start with the date, so the oldest come first.
        files = sorted(self._file.parent.glob("*.jsonl"))
        for file in files[:-KEPT_FILES]:
            file.unlink(missing_ok=True)
