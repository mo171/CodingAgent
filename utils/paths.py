from pathlib import Path


# Folders full of generated or third-party files: never useful search results.
IGNORED_DIRECTORIES = {"node_modules", "__pycache__", ".git", ".venv", "venv"}


def resolve_path(base: str | Path, path: str | Path) -> Path:
    path = Path(path)
    if path.is_absolute():
        return path.resolve()

    # Resolve after joining, so "../" cannot hide that a path leaves the base.
    return (Path(base).resolve() / path).resolve()


def display_path_rel_to_cwd(path: str, cwd: Path | None) -> str:
    try:
        p = Path(path)
    except Exception:
        return path

    if cwd:
        try:
            return str(p.relative_to(cwd))
        except ValueError:
            pass

    return str(p)


def ensure_parent_directory(path: str | Path) -> Path:
    path = Path(path)

    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def is_binary_file(path: str | Path) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
            return b"\x00" in chunk
    except (OSError, IOError):
        return False


def detect_newline(path: str | Path) -> str:
    """The line ending most lines of a file use, so that an edit can keep it."""
    try:
        content = Path(path).read_bytes()
    except OSError:
        return "\n"

    windows_endings = content.count(b"\r\n")
    return "\r\n" if windows_endings * 2 > content.count(b"\n") else "\n"


def write_text_file(path: str | Path, content: str, newline: str | None = None) -> None:
    """Write UTF-8 text, either exactly as given or with one line ending."""
    if newline is not None:
        content = content.replace("\r\n", "\n").replace("\n", newline)

    # newline="" stops Python from changing line endings on Windows.
    Path(path).write_text(content, encoding="utf-8", newline="")
