from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
from typing import Any
from client.response import TokenUsage
from config.config import Config
from config.loader import get_data_dir

logger = logging.getLogger(__name__)


def _upgrade(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sessions saved before Dec 2026 hold the messages of the last request."""
    log = []
    for message in messages:
        content = message.get("content") or ""
        if message["role"] == "user":
            log.append({"kind": "user", "content": content})
        elif message["role"] == "assistant":
            calls = message.get("tool_calls") or []
            log.append({"kind": "assistant", "content": content, "calls": calls})
        elif message["role"] == "tool":
            call_id = message.get("tool_call_id", "")
            log.append({"kind": "result", "content": content, "call_id": call_id})
    return log


@dataclass
class SessionSnapshot:
    session_id: str
    created_at: datetime
    updated_at: datetime
    turn_count: int
    log: list[dict[str, Any]]  # Conversation.to_list()
    total_usage: TokenUsage
    plan: dict[str, Any] | None = None  # approved, and not finished

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "turn_count": self.turn_count,
            "log": self.log,
            "total_usage": self.total_usage.__dict__,
            "plan": self.plan,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionSnapshot:
        return cls(
            session_id=data["session_id"],
            created_at=datetime.fromisoformat(data["created_at"]),
            updated_at=datetime.fromisoformat(data["updated_at"]),
            turn_count=data["turn_count"],
            log=data["log"] if "log" in data else _upgrade(data["messages"]),
            total_usage=TokenUsage(**data["total_usage"]),
            plan=data.get("plan"),
        )


class PersistenceManager:
    def __init__(self, config: Config | None = None):
        self.data_dir = get_data_dir(config)
        self.sessions_dir = self.data_dir / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoints_dir = self.data_dir / "checkpoints"
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.sessions_dir, 0o700)
        os.chmod(self.checkpoints_dir, 0o700)

    def save_plan(self, content: str, file: Path | None = None) -> Path:
        """A new version of a plan takes the place of the one before."""
        if file is None:
            folder = self.data_dir / "plans"
            folder.mkdir(mode=0o700, exist_ok=True)
            name = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            file = folder / f"{name}.md"
        file.write_text(content + "\n", encoding="utf-8")
        os.chmod(file, 0o600)
        return file

    def save_session(self, snapshot: SessionSnapshot) -> None:
        file_path = self.sessions_dir / f"{snapshot.session_id}.json"

        with open(file_path, "w", encoding="utf-8") as fp:
            json.dump(snapshot.to_dict(), fp, indent=2)

        os.chmod(file_path, 0o600)

    def load_session(self, session_id: str) -> SessionSnapshot | None:
        file_path = self.sessions_dir / f"{session_id}.json"

        if not file_path.exists():
            return None

        return self._read_snapshot(file_path)

    def _read_snapshot(self, file_path: Path) -> SessionSnapshot | None:
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            return SessionSnapshot.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.warning(f"Cannot read {file_path}: {e}")
            return None

    def list_sessions(self) -> list[dict[str, Any]]:
        return self._list_snapshots(self.sessions_dir)

    def list_checkpoints(self) -> list[dict[str, Any]]:
        return self._list_snapshots(self.checkpoints_dir)

    def _list_snapshots(self, directory: Path) -> list[dict[str, Any]]:
        snapshots = []
        for file_path in directory.glob("*.json"):
            snapshot = self._read_snapshot(file_path)
            if snapshot is None:
                continue
            snapshots.append(
                {
                    "checkpoint_id": file_path.stem,
                    "session_id": snapshot.session_id,
                    "created_at": snapshot.created_at.isoformat(),
                    "updated_at": snapshot.updated_at.isoformat(),
                    "turn_count": snapshot.turn_count,
                }
            )

        snapshots.sort(key=lambda x: x["updated_at"], reverse=True)
        return snapshots

    def save_checkpoint(self, snapshot: SessionSnapshot, name: str = "") -> str:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        checkpoint_id = f"{snapshot.session_id}_{timestamp}"
        # The name becomes part of a file name, so keep only harmless characters.
        safe_name = re.sub(r"[^\w-]+", "-", name).strip("-")[:50]
        if safe_name:
            checkpoint_id += f"_{safe_name}"
        file_path = self.checkpoints_dir / f"{checkpoint_id}.json"

        with open(file_path, "w", encoding="utf-8") as fp:
            json.dump(snapshot.to_dict(), fp, indent=2)
        os.chmod(file_path, 0o600)
        return checkpoint_id

    def load_checkpoint(self, checkpoint_id: str) -> SessionSnapshot | None:
        file_path = self.checkpoints_dir / f"{checkpoint_id}.json"

        if not file_path.exists():
            return None

        return self._read_snapshot(file_path)

    def get_files_path(self, checkpoint_id: str) -> Path:
        """Where the files of the project at that time are."""
        return self.checkpoints_dir / f"{checkpoint_id}.zip"
