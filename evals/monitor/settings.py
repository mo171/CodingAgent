"""Where the keys and the local files are."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

from evals.monitor.privacy import read_env

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "evals" / "results" / "runs"
STATE = ROOT / "evals" / "results" / "monitor"
KEY_FILE = ROOT / ".env"  # the only file with settings of this kind
EU = "https://cloud.langfuse.com"
REGIONS = {
    EU: "EU",
    "https://us.cloud.langfuse.com": "US",
    "https://jp.cloud.langfuse.com": "Japan",
    "https://hipaa.cloud.langfuse.com": "HIPAA",
}


class SettingsError(Exception):
    pass


@dataclass(frozen=True)
class Keys:
    public: str = field(repr=False)
    secret: str = field(repr=False)
    base_url: str

    @property
    def region(self) -> str:
        return REGIONS.get(self.base_url, f"own server {self.base_url}")


def load_keys(file: Path = KEY_FILE) -> Keys:
    """The environment wins over the file."""
    found = read_env(file.read_text("utf-8-sig")) if file.is_file() else {}
    values = {
        name: (os.environ.get(name) or found.get(name) or "").strip()
        for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")
    }
    missing = [name for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY") if not values[name]]
    if missing:
        raise SettingsError(
            f"{' and '.join(missing)} missing. Open your project in Langfuse, Settings, API Keys, "
            f"create a key, and write these lines into {file}:\n"
            "LANGFUSE_PUBLIC_KEY=pk-lf-...\nLANGFUSE_SECRET_KEY=sk-lf-...\n"
            f"LANGFUSE_BASE_URL={EU}\n"
            "The last line is for the EU region. Use the address you see in the browser."
        )
    public, secret = values["LANGFUSE_PUBLIC_KEY"], values["LANGFUSE_SECRET_KEY"]
    if not public.startswith("pk-lf-") or not secret.startswith("sk-lf-"):
        raise SettingsError(
            "The public key must start with pk-lf- and the secret key with sk-lf-. "
            f"Perhaps they are swapped. Look into {file} and into the environment."
        )
    base_url = (values["LANGFUSE_BASE_URL"] or EU).rstrip("/")
    if not base_url.startswith("https://") and "://127.0.0.1" not in base_url and "://localhost" not in base_url:
        raise SettingsError("LANGFUSE_BASE_URL must start with https://, or the key would be readable")
    return Keys(public, secret, base_url)
