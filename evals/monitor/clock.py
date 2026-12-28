"""The time, passed in, so that tests do not have to wait."""

from datetime import datetime, timezone
import time


class Clock:
    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def month(self) -> str:
        return datetime.fromtimestamp(self.now(), timezone.utc).strftime("%Y-%m")
