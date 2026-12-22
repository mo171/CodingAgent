from pathlib import Path
from typing import Any

from platformdirs import user_config_dir, user_data_dir
import tomli

from config.config import Config
from safety.trust import find_guarded, is_trusted
from utils.errors import ConfigError
import logging

logger = logging.getLogger(__name__)
CONFIG_FILE_NAME = "config.toml"

# Project instructions for the agent. The first file that exists is used.
AGENT_MD_FILES = ("AGENT.MD", "AGENT.md", "AGENTS.md")


def get_config_dir() -> Path:
    return Path(user_config_dir("ai-agent"))


def get_data_dir(config: Config | None = None) -> Path:
    """Where memory, sessions and checkpoints live.

    Uses `data_dir` from config.toml when set (relative paths are resolved
    against the working directory), otherwise the OS per-user data folder.
    """
    if config is not None and config.data_dir is not None:
        path = config.data_dir.expanduser()
        if not path.is_absolute():
            path = config.cwd / path
        return path.resolve()
    return Path(user_data_dir("ai-agent"))


def get_system_config_path() -> Path:
    return get_config_dir() / CONFIG_FILE_NAME


def _parse_toml(path: Path):
    try:
        with open(path, "rb") as f:
            return tomli.load(f)
    except tomli.TOMLDecodeError as e:
        raise ConfigError(f"Invalid TOML in {path}: {e}", config_file=str(path)) from e
    except (OSError, IOError) as e:
        raise ConfigError(
            f"Failed to read config file {path}: {e}", config_file=str(path)
        ) from e


def _get_project_config(cwd: Path) -> Path | None:
    current = cwd.resolve()
    agent_dir = current / ".ai-agent"

    if agent_dir.is_dir():
        config_file = agent_dir / CONFIG_FILE_NAME
        if config_file.is_file():
            return config_file

    return None


def _get_agent_md_files(cwd: Path) -> str | None:
    current = cwd.resolve()

    for file_name in AGENT_MD_FILES:
        agent_md_file = current / file_name
        if agent_md_file.is_file():
            return agent_md_file.read_text(encoding="utf-8")

    return None


def _merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _merge_dicts(result[key], value)
        else:
            result[key] = value

    return result


def get_untrusted(cwd: Path) -> dict[str, Any]:
    """What this project brings along that the user has not allowed: name -> content.
    Empty if there is nothing, or if it was allowed as it is now."""
    settings: dict[str, Any] = {}
    if path := _get_project_config(cwd):
        try:
            settings = _parse_toml(path)
        except ConfigError:
            pass  # load_config() says so, and then none of it counts
    guarded = find_guarded(cwd.resolve(), settings)
    return {} if is_trusted(cwd, guarded) else guarded


def _remove_untrusted(settings: dict[str, Any], untrusted: dict[str, Any]) -> None:
    for name in untrusted:
        if name == "model.base_url":
            del settings["model"]["base_url"]
        elif name in settings:
            del settings[name]


def load_config(cwd: Path | None) -> Config:
    cwd = cwd or Path.cwd()

    system_path = get_system_config_path()

    config_dict: dict[str, Any] = {}

    if system_path.is_file():
        try:
            config_dict = _parse_toml(system_path)
        except ConfigError as e:
            logger.warning(f"Skipping invalid system config: {e}")

    untrusted = get_untrusted(cwd)
    project_path = _get_project_config(cwd)
    if project_path:
        try:
            project_config_dict = _parse_toml(project_path)
            _remove_untrusted(project_config_dict, untrusted)
            config_dict = _merge_dicts(config_dict, project_config_dict)
        except ConfigError as e:
            logger.warning(f"Skipping invalid project config: {e}")

    if "cwd" not in config_dict:
        config_dict["cwd"] = cwd

    if "developer_instructions" not in config_dict:
        agent_md_content = _get_agent_md_files(cwd)
        if agent_md_content:
            config_dict["developer_instructions"] = agent_md_content

    try:
        config = Config(**config_dict)
    except Exception as e:
        raise ConfigError(f"Invalid configuration: {e}") from e

    config.untrusted = untrusted
    return config
