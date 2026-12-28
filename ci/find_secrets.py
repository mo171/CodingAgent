"""Keys in committed files. It says where one is and of what kind, never the key itself.

    python -m ci.find_secrets              all files that are committed or could be
    python -m ci.find_secrets --history    every line that any commit ever added

Tests need invented keys. ci/allowed_secrets.json lists them as the hash of the value and
the reason, so an allowed one is allowed in every file and a different one nowhere:

    python -m ci.find_secrets --hash       the hashes of what it finds, for that list
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

from ci.files import ROOT, list_files

ALLOWED = Path(__file__).with_name("allowed_secrets.json")
MOST_BYTES = 5_000_000

# The first that fits names the kind.
KINDS = {
    "Langfuse secret key": r"\bsk-lf-[A-Za-z0-9-]{8,}",
    "Langfuse public key": r"\bpk-lf-[A-Za-z0-9-]{8,}",
    "NVIDIA key": r"\bnvapi-[A-Za-z0-9_-]{8,}",
    "OpenAI or similar key": r"\bsk-[A-Za-z0-9_-]{16,}",
    "GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{16,}",
    "GitHub fine-grained token": r"\bgithub_pat_[A-Za-z0-9_]{16,}",
    "AWS key": r"\bAKIA[A-Z0-9]{16}\b",
    "Google key": r"\bAIza[A-Za-z0-9_-]{30,}",
    "Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
}
# name = "value", "name": "value", NAME=value
ASSIGNED = re.compile(
    r"(?i)[\w-]*(?:key|token|secret|passw(?:or)?d)[\"']?\s*[:=]\s*[\"']?"
    r"(?P<value>[A-Za-z0-9+/=_.-]{20,})"
)
PATTERNS = {kind: re.compile(pattern) for kind, pattern in KINDS.items()}
# Letters and digits by chance have about 4 bits per character or more, words and names less.
RANDOM_BITS = 3.7
# A name such as "cache-py310-linux_x86_64" has only short parts that mix both.
MIXED_PART = re.compile(r"(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9+=]{10,}")
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


@dataclass(frozen=True)
class Found:
    place: str
    kind: str
    hash: str

    def __str__(self) -> str:
        return f"{self.place}: {self.kind}"


def scan(text: str, file: str) -> list[Found]:
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        found += [Found(f"{file}:{number}", *hit) for hit in scan_line(line, file)]
    return found


def scan_line(line: str, file: str) -> list[tuple[str, str]]:
    """The kind and the hash of each secret in it."""
    hits: list[tuple[str, str]] = []
    taken: list[tuple[int, int]] = []
    for kind, pattern in PATTERNS.items():
        for match in pattern.finditer(line):
            if not any(match.start() < end and start < match.end() for start, end in taken):
                taken.append(match.span())
                # The first line of all private keys is the same. So one is allowed
                # only in its file.
                value = f"{file} {match[0]}" if kind == "private key" else match[0]
                hits.append((kind, _hash(value)))
    for match in ASSIGNED.finditer(line):
        start, end = match.span("value")
        if any(start < e and s < end for s, e in taken):
            continue
        if _looks_random(match["value"]):
            hits.append(("random value of a key, token or password", _hash(match["value"])))
    return hits


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _looks_random(value: str) -> bool:
    if UUID.search(value):
        return True
    if not MIXED_PART.search(value):
        return False
    counts = Counter(value)
    bits = -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())
    # A short value cannot reach as many.
    return bits >= min(RANDOM_BITS, math.log2(len(value)) * 0.8)


def read_allowed(file: Path = ALLOWED) -> dict[str, str]:
    allowed = json.loads(file.read_text("utf-8"))
    if silent := [key[:12] for key, reason in allowed.items() if not reason.strip()]:
        raise SystemExit(f"{file.name}: say why {', '.join(silent)} may stay")
    return allowed


def scan_files(root: Path = ROOT) -> list[Found]:
    found = []
    for name in list_files(root=root):
        content = (root / name).read_bytes()
        if len(content) > MOST_BYTES:
            raise SystemExit(f"{name} is too large to be looked at")
        found += scan(content.decode("utf-8", "replace"), name)
    return found


def scan_history(root: Path = ROOT) -> list[Found]:
    log = subprocess.run(
        ["git", "log", "--all", "-p", "-U0", "--no-color", "--no-ext-diff", "--text",
         "--format=commit %h"],
        cwd=root, check=True, capture_output=True,
    ).stdout.decode("utf-8", "replace")
    found, commit, file, number = [], "", "", 0
    for line in log.splitlines():
        if line.startswith("commit "):
            commit = line.removeprefix("commit ")
        elif line.startswith("+++ "):
            file = line[4:].removeprefix("b/")
        elif start := re.match(r"@@ -\S+ \+(\d+)", line):
            number = int(start[1])
        elif line.startswith("+"):
            place = f"{commit} {file}:{number}"
            found += [Found(place, *hit) for hit in scan_line(line[1:], file)]
            number += 1
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--hash", action="store_true")
    options = parser.parse_args()
    allowed = read_allowed()
    everything = scan_history() if options.history else scan_files()
    found = [one for one in everything if one.hash not in allowed]
    for one in found:
        print(f"{one}  {one.hash}" if options.hash else one)
    if options.history:
        # An invented key that a test once had stays in the history, so it stays allowed.
        everything += scan_files()
        unused = set(allowed) - {one.hash for one in everything}
        for key in sorted(unused):
            print(f"No longer needed in {ALLOWED.name}: {key[:12]} ({allowed[key]})")
        found += [Found(ALLOWED.name, "unused", key) for key in unused]
    print(f"{len(found)} problems, {len(everything)} places looked like a key")
    if found and not options.history:
        print("A real key: revoke it first, then remove it. An invented one: see --hash.")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
