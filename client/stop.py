"""Why the model stopped. Every provider signal gets a name here, and nowhere else."""

from enum import Enum
import re

import httpx
from openai import APIConnectionError, APIError, RateLimitError


class Stop(str, Enum):
    DONE = "done"
    TOOL_CALLS = "tool_calls"
    CUT_OFF = "cut_off"  # the output limit, or a stream that broke off
    EMPTY = "empty"
    FILTERED = "filtered"
    OVERFLOW = "overflow"  # the request is longer than the model allows
    RETRYABLE = "retryable"  # may work in a moment
    AUTH = "auth"
    FAILED = "failed"  # the same request would fail again


FINISHED = {"stop", "end_turn", "stop_sequence", "eos", "tool_calls", "function_call"}
CUT_OFF = {"length", "max_tokens", "max_output_tokens"}

AUTH_STATUSES = {401, 403}
RETRYABLE_STATUSES = {408, 409, 425, 429}
OVERFLOW_STATUSES = {None, 400, 413, 422}
OVERFLOW_PATTERN = re.compile(
    r"context[ _](length|window|limit|size)|maximum context|too many (input )?tokens"
    r"|(prompt|input|request) is too long|reduce the length of the messages",
    re.IGNORECASE,
)
# Waiting does not help when the account is empty.
NO_CREDIT_PATTERN = re.compile(r"insufficient[_ ](quota|credits?|balance)", re.IGNORECASE)


def read_finish_reason(reason: str | None, has_text: bool, has_calls: bool) -> Stop:
    """What the end of a reply means. An unknown reason never counts as done."""
    if reason in CUT_OFF or reason is None:
        return Stop.CUT_OFF
    if reason == "content_filter":
        return Stop.FILTERED
    if reason == "error":
        return Stop.RETRYABLE
    if reason not in FINISHED:
        return Stop.FAILED
    if has_calls:
        return Stop.TOOL_CALLS
    if not has_text:
        return Stop.EMPTY
    # It announced a tool call that never arrived.
    if reason in {"tool_calls", "function_call"}:
        return Stop.CUT_OFF
    return Stop.DONE


def read_error(error: Exception, message: str) -> Stop:
    """What an error means for the next step. `message` is all the provider said."""
    if isinstance(error, (APIConnectionError, httpx.TransportError)):
        return Stop.RETRYABLE
    if not isinstance(error, APIError):
        return Stop.FAILED  # a mistake in this program

    status = _get_status(error)
    if status in AUTH_STATUSES:
        return Stop.AUTH
    if NO_CREDIT_PATTERN.search(f"{error.code} {message}"):
        return Stop.FAILED
    if status in OVERFLOW_STATUSES and OVERFLOW_PATTERN.search(f"{error.code} {message}"):
        return Stop.OVERFLOW
    if isinstance(error, RateLimitError) or status in RETRYABLE_STATUSES:
        return Stop.RETRYABLE
    # Without a status the request was accepted and the provider failed later.
    if status is None or status >= 500:
        return Stop.RETRYABLE
    return Stop.FAILED


def _get_status(error: APIError) -> int | None:
    """The HTTP status. Inside a stream it is only part of the message body."""
    status = getattr(error, "status_code", None) or error.code
    try:
        status = int(status)
    except (TypeError, ValueError):
        return None
    return status if 400 <= status <= 599 else None


def get_retry_after(error: Exception) -> float | None:
    """How many seconds the provider asks to wait."""
    response = getattr(error, "response", None)
    try:
        return max(0.0, float(response.headers["retry-after"]))
    except (AttributeError, KeyError, ValueError):
        return None
