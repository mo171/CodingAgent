"""Speaks to Langfuse over HTTP, not faster than the free plan allows."""

from __future__ import annotations

from collections import deque
import gzip
from typing import Any

import httpx

from evals.monitor.clock import Clock
from evals.monitor.privacy import Admitted
from evals.monitor.settings import Keys

SPANS = "/api/public/otel/v1/traces"
SCORES = "/api/public/scores"
STEPS = "/api/public/v2/observations"
ITEMS = "/api/public/dataset-items"
DATASETS = "/api/public/v2/datasets"
CONFIGS = "/api/public/score-configs"
LABELS = "/api/public/v3/scores"
PROJECTS = "/api/public/projects"
# Requests per minute of the free plan, a little less than allowed.
RATES = {"tracing": 900, "datasets": 90, "general": 27}
TIMEOUT = httpx.Timeout(15, connect=5)
TRIES = 6
MAX_WAIT = 120


class ApiError(Exception):
    pass


def bucket(path: str) -> str:
    if path == SPANS:
        return "tracing"
    return "datasets" if path.startswith((ITEMS, DATASETS)) else "general"


class Api:
    def __init__(self, keys: Keys, clock: Clock | None = None):
        self._clock = clock or Clock()
        self._base = keys.base_url
        self._http = httpx.Client(
            base_url=keys.base_url,
            auth=(keys.public, keys.secret),
            headers={"x-langfuse-ingestion-version": "4"},
            timeout=TIMEOUT,
        )
        self._sent: dict[str, deque[float]] = {name: deque() for name in RATES}

    def close(self) -> None:
        self._http.close()

    def wait_time(self, path: str) -> float:
        """How long until this kind of request is allowed again."""
        name, now = bucket(path), self._clock.now()
        sent = self._sent[name]
        while sent and sent[0] <= now - 60:
            sent.popleft()
        return sent[0] + 60 - now if len(sent) >= RATES[name] else 0

    def post_bytes(self, path: str, body: bytes) -> httpx.Response:
        """One attempt, for the outbox, which keeps everything packed."""
        self._sent[bucket(path)].append(self._clock.now())
        headers = {"Content-Type": "application/json", "Content-Encoding": "gzip"}
        if path != SPANS:
            # Only this address unpacks. Any other says "Invalid JSON" (tried 28 Dec 2026).
            body = gzip.decompress(body)
            del headers["Content-Encoding"]
        return self._http.post(path, content=body, headers=headers)

    def find_steps(self, trace: str) -> set[str]:
        """The ids of the steps that are there. One attempt, for the outbox: raises an
        httpx.HTTPError if it cannot be said now."""
        found: set[str] = set()
        params = {"traceId": trace, "fields": "core", "limit": 1000}
        while True:
            self._sent[bucket(STEPS)].append(self._clock.now())
            response = self._http.get(STEPS, params=params)
            response.raise_for_status()
            answer = response.json()
            found |= {step["id"] for step in answer["data"]}
            if not answer["meta"].get("cursor"):
                return found
            params["cursor"] = answer["meta"]["cursor"]

    def request(self, method: str, path: str, **details: Any) -> Any:
        """For everything that can be repeated: it waits and tries again."""
        problem = ""
        for number in range(TRIES):
            self._clock.sleep(self.wait_time(path))
            self._sent[bucket(path)].append(self._clock.now())
            wait = min(2.0**number, 30)
            try:
                response = self._http.request(method, path, **details)
            except httpx.TransportError as error:
                problem = f"no answer ({type(error).__name__})"
            else:
                if response.is_success:
                    return self._read(response, path)
                problem = describe(response)
                if response.status_code == 429:
                    wait = read_retry_after(response) or wait
                elif response.status_code < 500:
                    raise ApiError(f"{method} {path}: {problem}")
            if wait > MAX_WAIT:
                raise ApiError(f"{method} {path}: {problem}. Try again in {wait:.0f} seconds")
            if number < TRIES - 1:
                self._clock.sleep(wait)
        raise ApiError(f"{method} {path} failed {TRIES} times: {problem}")

    def _read(self, response: httpx.Response, path: str) -> Any:
        try:
            return response.json()
        except ValueError:
            raise ApiError(f"{self._base}{path} gave no JSON. Is LANGFUSE_BASE_URL right?") from None

    def get_pages(self, path: str, **params: Any) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        page = 1
        while True:
            answer = self.request("GET", path, params=params | {"page": page, "limit": 100})
            found += answer["data"]
            if page >= answer["meta"]["totalPages"]:
                return found
            page += 1

    def send_item(self, admitted: Admitted) -> dict[str, Any]:
        if not isinstance(admitted, Admitted) or admitted.kind != "item":
            raise TypeError("Only an item that passed the gate may be sent")
        return self.request("POST", ITEMS, json=admitted.entries[0])

    def project(self) -> dict[str, Any]:
        found = self.request("GET", PROJECTS)["data"]
        if len(found) != 1:
            raise ApiError(f"The key belongs to {len(found)} projects. It needs to be a project key")
        return found[0]


def read_retry_after(response: httpx.Response) -> float | None:
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


def describe(response: httpx.Response) -> str:
    text = " ".join(response.text.split())[:300]
    hint = ""
    if response.status_code in (401, 403):
        hint = ". Is the key right, and does it belong to this region?"
    return f"HTTP {response.status_code} {text}{hint}"
