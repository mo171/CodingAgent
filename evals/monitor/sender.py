"""Empties the outbox. Whatever Langfuse answers, nothing is lost without a word."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from evals.monitor.api import SCORES, SPANS, STEPS, Api, describe, read_retry_after
from evals.monitor.clock import Clock
from evals.monitor.outbox import SEEN_AFTER, Outbox, Payload

logger = logging.getLogger(__name__)

PATHS = {"scores": SCORES, "spans": SPANS}
MONTHLY_BUDGET = 50_000  # the free plan
DEFAULT_LIMIT = 45_000
WARN_AT = 0.8
LONGEST_PAUSE = 60
KEY_PAUSE = 60  # a wrong key does not get right by itself
# These say that the content is wrong. The same bytes would be refused again.
FINAL = {400, 413, 415, 422}


class Sender:
    def __init__(self, outbox: Outbox, api: Api, clock: Clock, limit: int = DEFAULT_LIMIT):
        self._outbox = outbox
        self._api = api
        self._clock = clock
        self._limit = limit
        self._failures = 0
        self._pause_until = {"scores": 0.0, "spans": 0.0}
        self._warned: set[tuple[str, str]] = set()
        self._said = ""

    @property
    def resting(self) -> bool:
        """Nothing can be sent right now, though something may be waiting."""
        return all(until > self._clock.now() for until in self._pause_until.values())

    def step(self, most: int = 50) -> int:
        """Send what is due. Returns how many payloads were taken."""
        return sum(self._send_kind(kind, most) for kind in PATHS)

    def over_limit(self) -> bool:
        """Scores are few, and they are the result: they always go."""
        units = self._outbox.units(self._clock.month())
        used = sum(units.values())
        self._warn_about(used)
        return used >= self._limit

    def _warn_about(self, used: int) -> None:
        month = self._clock.month()
        if used >= self._limit * WARN_AT and (month, "near") not in self._warned:
            self._warned.add((month, "near"))
            logger.warning(f"{used} of {self._limit} units of this month are used")
        if used >= self._limit and (month, "over") not in self._warned:
            self._warned.add((month, "over"))
            logger.error(
                f"The limit of {self._limit} units is reached. Steps are kept in the local queue "
                "until next month, or until you raise --limit. Scores are still sent"
            )

    def _send_kind(self, kind: str, most: int) -> int:
        taken = 0
        for _ in range(most):
            now = self._clock.now()
            if self._pause_until[kind] > now or self._api.wait_time(PATHS[kind]) > 0:
                break
            if kind == "spans" and self.over_limit():
                break
            payload = self._outbox.next(kind, now)
            if payload is None:
                break
            taken += self._send(payload)
        return taken

    def _look(self, payload: Payload) -> None:
        """It may have arrived last time. A score replaces itself, but a step would be there
        twice."""
        if wait := self._api.wait_time(STEPS):
            self._outbox.retry(payload, self._clock.now() + wait, "waits to look what has arrived")
            return
        try:
            there = self._api.find_steps(payload.trace)
        except httpx.HTTPError as error:
            self._fail(payload, f"cannot see what has arrived ({type(error).__name__})")
            return
        self._outbox.keep_missing(payload, there)

    def _send(self, payload: Payload) -> bool:
        if payload.unsure and payload.kind == "spans":
            self._look(payload)
            return False
        self._outbox.begin(payload)
        try:
            response = self._api.post_bytes(PATHS[payload.kind], payload.body)
        except httpx.TransportError as error:
            self._fail(payload, f"no answer ({type(error).__name__})")
            return False
        status = response.status_code
        # A page instead of an answer: the address leads to something else.
        is_page = "html" in response.headers.get("content-type", "")
        if response.is_success and not is_page:
            self._failures = 0
            self._say("")
            self._outbox.accept(payload, _find_problem(response))
            return True
        if status in FINAL:
            self._outbox.refuse(payload, describe(response))
        elif status == 429:
            wait = read_retry_after(response)
            self._pause(payload.kind, 30 if wait is None else wait)
            self._outbox.retry(payload, self._clock.now(), "too many requests")
        elif status >= 500 or status == 408:
            self._fail(payload, describe(response))
        else:  # the key or the address is wrong, not the content
            for kind in PATHS:
                self._pause(kind, KEY_PAUSE)
            self._outbox.retry(payload, self._clock.now(), describe(response))
            self._say(f"{describe(response)} Nothing is lost, it is tried again every minute")
        return False

    def _pause(self, kind: str, seconds: float) -> None:
        self._pause_until[kind] = max(self._pause_until[kind], self._clock.now() + seconds)

    def _fail(self, payload: Payload, problem: str) -> None:
        """The server gets a rest. This payload a longer one, so that others are not held up
        if the reason lies in it."""
        self._failures += 1
        for kind in PATHS:
            self._pause(kind, min(2.0 ** (self._failures - 1), LONGEST_PAUSE))
        rest = max(min(2.0**payload.attempts * 2, 600), SEEN_AFTER)
        self._outbox.retry(payload, self._clock.now() + rest, problem, unsure=True)
        self._say(f"Langfuse cannot be reached or has a problem: {problem}. It is tried again")

    def _say(self, problem: str) -> None:
        if problem and problem != self._said:
            logger.warning(problem)
        elif self._said and not problem:
            logger.warning("Langfuse takes data again")
        self._said = problem


def _find_problem(response: httpx.Response) -> str:
    """Taken, but not all of it. Which part, it does not say, so nothing is repeated."""
    try:
        answer: Any = response.json()
    except ValueError:
        return ""
    if not isinstance(answer, dict):
        return ""
    if response.status_code == 207 and answer.get("rejected"):
        reasons = "; ".join(str(e.get("message")) for e in answer.get("errors", []))
        return f"{answer['rejected']} of these scores were not taken: {reasons}"[:1000]
    partial = answer.get("partialSuccess") or {}
    if int(partial.get("rejectedSpans") or 0):
        return f"{partial['rejectedSpans']} of these steps were not taken: {partial.get('errorMessage')}"
    return ""
