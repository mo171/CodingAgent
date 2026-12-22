import importlib.util
import inspect
import logging
from pathlib import Path
import sys
from typing import Any
from config.config import Config
from config.loader import get_config_dir, get_untrusted
from tools.base import Tool
from tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


class ToolDiscoveryManager:
    def __init__(self, config: Config, registry: ToolRegistry):
        self.config = config
        self.registry = registry

    def _load_tool_modules(self, file_path: Path) -> Any:
        module_name = f"discovered_tool_{file_path.stem}"
        spec = importlib.util.spec_from_file_location(module_name, file_path)

        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load spec from {file_path}")

        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module

        spec.loader.exec_module(module)
        return module

    def _find_tool_classes(self, module: Any) -> list[type[Tool]]:
        tools: list[type[Tool]] = []

        for name in dir(module):
            obj = getattr(module, name)
            if (
                inspect.isclass(obj)
                and issubclass(obj, Tool)
                and obj is not Tool
                and obj.__module__ == module.__name__
            ):
                tools.append(obj)

        return tools

    def discover_from_directory(self, directory: Path) -> None:
        tool_dir = directory / ".ai-agent" / "tools"

        if not tool_dir.exists() or not tool_dir.is_dir():
            return

        for py_file in tool_dir.glob("*.py"):
            try:
                if py_file.name.startswith("__"):
                    continue

                module = self._load_tool_modules(py_file)
                tool_classes = self._find_tool_classes(module)

                if not tool_classes:
                    continue

                for tool_class in tool_classes:
                    tool = tool_class(self.config)
                    self.registry.register(tool)
            except Exception as e:
                # One broken file must not stop the others, but say what happened.
                logger.warning(f"Skipping custom tool {py_file}: {e}")

    def discover_all(self) -> None:
        # Loading a tool runs its code, so the project needs the user's trust first.
        untrusted = get_untrusted(self.config.cwd)
        if any(name.startswith("tools/") for name in untrusted):
            logger.warning(f"The tools of {self.config.cwd} are not trusted and not loaded")
        else:
            self.discover_from_directory(self.config.cwd)
        self.discover_from_directory(get_config_dir())
