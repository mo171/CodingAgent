"""A project may bring its own tools, hooks and settings. They can run any code, so
they count only after the user has said yes to exactly this content."""

from __future__ import annotations
import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir

logger = logging.getLogger(__name__)

# These parts of a project's config.toml run something, or allow more than the user did.
GUARDED_SETTINGS = (
    "hooks",
    "hooks_enabled",
    "mcp_servers",
    "approval",
    "shell_environment",
)


def get_store() -> Path:
    """Always in the user's own folder. A project can move `data_dir`, not this."""
    return Path(user_config_dir("ai-agent")) / "trusted_folders.json"


def find_guarded(folder: Path, settings: dict[str, Any]) -> dict[str, Any]:
    """What of a project needs trust: name -> content."""
    guarded = {key: settings[key] for key in GUARDED_SETTINGS if key in settings}
    model = settings.get("model")
    # The user's own key would be sent to an address that the project chose.
    if isinstance(model, dict) and "base_url" in model and not model.get("api_key"):
        guarded["model.base_url"] = model["base_url"]
    for file in find_tool_files(folder):
        try:
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
        except OSError as e:
            digest = f"unreadable: {e}"
        guarded[f"tools/{file.name}"] = digest
    return guarded


def find_tool_files(folder: Path) -> list[Path]:
    files = sorted((folder / ".ai-agent" / "tools").glob("*.py"))
    return [file for file in files if not file.name.startswith("__")]


def is_trusted(folder: Path, guarded: dict[str, Any]) -> bool:
    return not guarded or _load().get(_key(folder)) == _fingerprint(guarded)


def trust(folder: Path, guarded: dict[str, Any]) -> None:
    store = get_store()
    known = _load()
    known[_key(folder)] = _fingerprint(guarded)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps(known, indent=2), encoding="utf-8")


def _load() -> dict[str, str]:
    try:
        known = json.loads(get_store().read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning(f"Cannot read the trusted folders, so none is trusted: {e}")
        return {}
    return known if isinstance(known, dict) else {}


def _key(folder: Path) -> str:
    return os.path.normcase(folder.resolve())


def _fingerprint(guarded: dict[str, Any]) -> str:
    text = json.dumps(guarded, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
