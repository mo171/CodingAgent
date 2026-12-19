"""Which files of a project does a file import? For Python, JavaScript and TypeScript.

Every language has its own import rules. For all others, names are all there is to go by.
"""

from collections.abc import Callable, Iterator
import posixpath
import re

PYTHON = (".py", ".pyi")
JAVASCRIPT = (
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".d.ts",
    ".vue", ".svelte", ".astro",
)  # fmt: skip

_PYTHON_FROM = re.compile(
    r"^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]*(\([^)]*\)|[^\n]*)", re.MULTILINE
)
_PYTHON_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n#]+)", re.MULTILINE)
_JAVASCRIPT_SOURCE = re.compile(
    r"""(?:\bfrom|\bimport|\b(?:import|require)\s*\()\s*(['"`])([^'"`\n]+)\1"""
)


def has_import_rules(path: str) -> bool:
    return path.endswith(PYTHON + JAVASCRIPT)


class ImportGraph:
    def __init__(self, files: list[str], read: Callable[[str], str]):
        self._files = set(files)
        self._read = read
        self._imports: dict[str, set[str]] = {}
        self._by_name: dict[str, list[str]] = {}
        for file in files:
            self._by_name.setdefault(posixpath.basename(file), []).append(file)

    def reaches(self, start: str, target: str, steps: int) -> bool:
        """Does a file import the target, itself or through other files?"""
        current = {start}
        for _ in range(steps):
            current = {found for file in current for found in self.get_imports(file)}
            if target in current:
                return True
        return False

    def get_imports(self, file: str) -> set[str]:
        if file not in self._imports:
            find = (
                self._find_python
                if file.endswith(PYTHON)
                else self._find_javascript if file.endswith(JAVASCRIPT) else None
            )
            self._imports[file] = set(find(file)) if find else set()
        return self._imports[file]

    def _find_python(self, file: str) -> Iterator[str]:
        text = self._read(file)
        modules: list[tuple[int, str]] = []  # leading dots, and the path behind them

        for dots, module, names in _PYTHON_FROM.findall(text):
            base = module.replace(".", "/")
            modules.append((len(dots), base))
            # "from tools import grep" may mean a name in tools, or the file grep.
            for name in re.sub(r"#.*", "", names).strip("()").split(","):
                if word := re.match(r"\s*(\w+)", name):
                    modules.append((len(dots), posixpath.join(base, word[1])))
        for names in _PYTHON_IMPORT.findall(text):
            for name in names.split(","):
                if word := re.match(r"\s*([\w.]+)", name):
                    modules.append((0, word[1].replace(".", "/")))

        for dots, module in modules:
            forms = [f"{module}.py", f"{module}.pyi", f"{module}/__init__.py"]
            if dots:
                folder = posixpath.join(posixpath.dirname(file), *[".."] * (dots - 1))
                yield from self._get_existing(folder, forms)
            else:
                yield from self._get_nearest(file, forms)

    def _find_javascript(self, file: str) -> Iterator[str]:
        for _, source in _JAVASCRIPT_SOURCE.findall(self._read(file)):
            # In TypeScript, "./api.js" may stand for the file api.ts.
            bases = [source, re.sub(r"\.[mc]?jsx?$", "", source)]
            endings = ["", *JAVASCRIPT, *(f"/index{ending}" for ending in JAVASCRIPT)]
            forms = list(dict.fromkeys(b + ending for b in bases for ending in endings))

            if source.startswith("."):
                yield from self._get_existing(posixpath.dirname(file), forms)
            elif "/" in source:
                # "@/lib/api" is an alias. Most of them name the end of the path.
                forms = [re.sub(r"^[@~#]/?", "", form) for form in forms]
                yield from self._get_nearest(file, forms)

    def _get_existing(self, folder: str, forms: list[str]) -> Iterator[str]:
        for form in forms:
            path = posixpath.normpath(posixpath.join(folder, form))
            if path in self._files:
                yield path
                return

    def _get_nearest(self, file: str, forms: list[str]) -> Iterator[str]:
        """Projects keep code in "src" or "backend", so compare the ends of paths."""
        found = [
            path
            for form in forms
            for path in self._by_name.get(posixpath.basename(form), [])
            if f"/{path}".endswith(f"/{form}")
        ]
        if found:
            yield max(found, key=lambda path: (_count_shared(file, path), -len(path)))


def _count_shared(first: str, second: str) -> int:
    return len(posixpath.commonpath([f"/{first}", f"/{second}"]))
