from datetime import datetime
import logging
import os
from pathlib import Path
import shutil

from config.config import Config
from config.loader import get_data_dir

logger = logging.getLogger(__name__)

KEPT_FOLDERS = 20


class ResultStore:
    """Keeps tool results that are too long to show, so the model can look things up."""

    def __init__(self, config: Config, session_id: str):
        started = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._folder: Path = get_data_dir(config) / "results" / f"{started}_{session_id[:8]}"
        self._files: dict[int, Path] = {}
        self._start = 0

    def start_again(self) -> None:
        """The numbers of a new conversation begin with 0 again."""
        self._files = {}
        self._start += 1

    def get(self, number: int) -> Path | None:
        return self._files.get(number)

    def save(self, number: int, content: str) -> None:
        if number in self._files:
            return
        file = self._folder / f"{self._start}-{number}.txt"
        try:
            if not self._folder.exists():
                self._folder.mkdir(parents=True)
                os.chmod(self._folder, 0o700)
                self._remove_old()
            file.write_text(content, encoding="utf-8", errors="replace")
        except OSError as e:
            # The model still sees the start and the end.
            logger.warning(f"Cannot keep a long result in {file}: {e}")
            return
        self._files[number] = file

    def _remove_old(self) -> None:
        # The names start with the date, so the oldest come first.
        folders = sorted(f for f in self._folder.parent.iterdir() if f.is_dir())
        for folder in folders[:-KEPT_FOLDERS]:
            shutil.rmtree(folder, ignore_errors=True)
