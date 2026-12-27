"""What was said, and what of it the model gets to see.

The log is only ever added to. Shortening an old result or summarising the start does
not change an entry: it adds one that says so. `messages()` is the only place that
turns the log into a request, so nothing else can lose anything.
"""

from __future__ import annotations
from dataclasses import asdict, dataclass, field
from enum import Enum
from functools import lru_cache
import json
import logging
from typing import Any

from client.response import TokenUsage
from config.config import Config
from context.results import ResultStore
from utils.text import count_tokens, truncate_middle

logger = logging.getLogger(__name__)

# The most of one tool result that is ever shown. All of it is kept in a file.
MAX_RESULT_CHARS = 50_000
MIN_RESULT_CHARS = 200
CLEARED = "[Old tool result cleared]"
INTERRUPTED = "Tool call was interrupted before it finished."
REQUEST_HEADER = "The current request of the user, word for word:"

# Old results are cleared in one go and not one by one: every change in the middle of
# a request makes the provider read all that follows again.
KEEP_RESULT_TOKENS = 40_000
CLEAR_AT_LEAST_TOKENS = 20_000
# What stays word for word when the start is summarised.
KEEP_RECENT_TOKENS = 20_000
MAX_RESERVED_TOKENS = 16_000
TOKENS_PER_MESSAGE = 4


# The same texts are counted before every request.
count = lru_cache(maxsize=2_048)(count_tokens)


class Kind(str, Enum):
    USER = "user"
    NOTE = "note"  # from the harness, never mistaken for the user
    ASSISTANT = "assistant"
    RESULT = "result"
    # Decisions about what to show. `until` is the number of entries they cover.
    SUMMARY = "summary"
    SHORTEN = "shorten"


@dataclass(frozen=True)
class Entry:
    kind: Kind
    content: str = ""
    calls: list[dict[str, Any]] = field(default_factory=list)  # ASSISTANT
    finished: bool = True  # ASSISTANT: False if the reply broke off with an error
    call_id: str = ""  # RESULT
    success: bool = True  # RESULT
    from_user: bool = False  # RESULT: an answer of the user, which is never cleared
    until: int = 0  # SUMMARY, SHORTEN
    max_chars: int = 0  # SHORTEN


class Conversation:
    # The tests set this. Then a broken rule is an error and not only logged.
    strict = False

    def __init__(self, config: Config, system_prompt: str, results: ResultStore):
        self.config = config
        self.system_prompt = system_prompt
        self.results = results
        self.total_usage = TokenUsage()
        self.clear()

    def clear(self) -> None:
        self._log: list[Entry] = []
        self._shortened: list[Entry] = []  # the SHORTEN entries of the log
        self.results.start_again()
        self._shown: dict[int, tuple[int, str, int]] = {}
        self._forget_limits()

    def _forget_limits(self) -> None:
        self._model = self.config.model_name
        self._undercount = 1.0  # what the provider counts, divided by what we count
        self._too_long: int | None = None  # our count of a request that was refused
        self._sent = 0

    # ── Adding ────────────────────────────────────────────

    def _shorten(self, until: int, max_chars: int) -> None:
        entry = Entry(Kind.SHORTEN, until=until, max_chars=max_chars)
        self._log.append(entry)
        self._shortened.append(entry)

    def add_user(self, content: str) -> None:
        self._log.append(Entry(Kind.USER, content))

    def add_note(self, content: str) -> None:
        self._log.append(Entry(Kind.NOTE, content))

    def add_assistant(
        self, content: str, calls: list[dict[str, Any]], finished: bool = True
    ) -> None:
        self._log.append(Entry(Kind.ASSISTANT, content, calls, finished))

    def add_result(
        self,
        call_id: str,
        content: str,
        success: bool = True,
        full: str | None = None,
        from_user: bool = False,
    ) -> None:
        """`full` is everything, if `content` is already shortened."""
        if full or len(content) > MAX_RESULT_CHARS:
            self.results.save(len(self._log), full or content)
        self._log.append(
            Entry(
                Kind.RESULT,
                content,
                call_id=call_id,
                success=success,
                from_user=from_user,
            )
        )

    def add_summary(self, content: str, until: int) -> None:
        self._log.append(Entry(Kind.SUMMARY, content, until=until))

    # ── Looking at the log ────────────────────────────────

    @property
    def log(self) -> tuple[Entry, ...]:
        return tuple(self._log)

    @property
    def message_count(self) -> int:
        spoken = {Kind.USER, Kind.ASSISTANT, Kind.RESULT}
        return sum(entry.kind in spoken for entry in self._log)

    @property
    def summarised(self) -> int:
        """The number of entries that a summary stands for."""
        return self._log[self._last(Kind.SUMMARY)].until if self._has_summary else 0

    @property
    def _has_summary(self) -> bool:
        return self._last(Kind.SUMMARY) >= 0

    def _last(self, *kinds: Kind) -> int:
        for index in range(len(self._log) - 1, -1, -1):
            if self._log[index].kind in kinds:
                return index
        return -1

    def _unread_start(self) -> int:
        """The first entry whose results the model has not answered yet."""
        for index in range(len(self._log) - 1, -1, -1):
            entry = self._log[index]
            if entry.kind is Kind.ASSISTANT and entry.finished:
                # The results of its own calls came after it.
                return index if entry.calls else index + 1
        return 0

    # ── The request ───────────────────────────────────────

    def messages(self) -> list[dict[str, Any]]:
        """What the model gets to see. Changes nothing."""
        return [message for message, _ in self._build()]

    def size(self) -> int:
        """Our count of the tokens in messages()."""
        return sum(tokens for _, tokens in self._build())

    def _build(self) -> list[tuple[dict[str, Any], int]]:
        parts = [self._message("system", self.system_prompt)]
        start = self.summarised

        if self._has_summary:
            text = self._log[self._last(Kind.SUMMARY)].content
            request = self._last(Kind.USER)
            if 0 <= request < start:
                text += f"\n\n{REQUEST_HEADER}\n\n{self._log[request].content}"
            parts.append(self._message("user", text))

        index = start
        while index < len(self._log):
            entry = self._log[index]
            index += 1
            if entry.kind in {Kind.USER, Kind.NOTE}:
                parts.append(self._message("user", entry.content))
            elif entry.kind is Kind.ASSISTANT:
                message, tokens = self._message("assistant", entry.content)
                if entry.calls:
                    message["tool_calls"] = entry.calls
                    tokens += self._count(json.dumps(entry.calls))
                    if not entry.content:
                        del message["content"]
                parts.append((message, tokens))

                # Every call gets exactly one result, right behind it. Some providers
                # use the same ids again later, so only these entries count.
                results = {}
                while index < len(self._log) and self._log[index].kind in {
                    Kind.RESULT,
                    Kind.SHORTEN,
                    Kind.SUMMARY,
                }:
                    if self._log[index].kind is Kind.RESULT:
                        results.setdefault(self._log[index].call_id, index)
                    index += 1
                for call in entry.calls:
                    parts.append(self._result(call["id"], results.get(call["id"])))

        return self._merge_users(parts)

    def _message(self, role: str, content: str) -> tuple[dict[str, Any], int]:
        tokens = self._count(content) + TOKENS_PER_MESSAGE
        return {"role": role, "content": content}, tokens

    def _result(self, call_id: str, index: int | None) -> tuple[dict[str, Any], int]:
        if index is None:
            message, tokens = self._message("tool", INTERRUPTED)
        else:
            text, tokens = self._show(index)
            message = {"role": "tool", "content": text}
        return {**message, "tool_call_id": call_id}, tokens + TOKENS_PER_MESSAGE

    def _show(self, index: int) -> tuple[str, int]:
        """A result as far as it is shown, and its tokens."""
        max_chars = self._max_chars(index)
        cached = self._shown.get(index)
        if cached and cached[0] == max_chars:
            return cached[1], cached[2]

        text = self._log[index].content
        if max_chars == 0:
            text = CLEARED
        elif len(text) > max_chars:
            text = truncate_middle(text, max_chars)
        if max_chars and (file := self.results.get(index)):
            text = f"[Shortened. All of it is in {file}]\n{text}"
        tokens = self._count(text)
        self._shown[index] = (max_chars, text, tokens)
        return text, tokens

    def _max_chars(self, index: int) -> int:
        limits = [e.max_chars for e in self._shortened if e.until > index]
        if self._log[index].from_user:
            limits = [limit for limit in limits if limit > 0]
        return min([MAX_RESULT_CHARS, *limits])

    @staticmethod
    def _merge_users(parts: list[tuple[dict[str, Any], int]]):
        """Some providers refuse two messages of the user in a row."""
        merged: list[tuple[dict[str, Any], int]] = []
        for message, tokens in parts:
            if merged and message["role"] == merged[-1][0]["role"] == "user":
                before, count = merged[-1]
                content = f"{before['content']}\n\n{message['content']}"
                merged[-1] = ({"role": "user", "content": content}, count + tokens)
            else:
                merged.append((message, tokens))
        return merged

    def _count(self, text: str) -> int:
        return count(text, self.config.model_name)

    # ── The limit ─────────────────────────────────────────

    def limit(self) -> int:
        """How large a request may be, tools included, in our own count."""
        if self._model != self.config.model_name:
            self._forget_limits()
        window = self.config.model.context_window
        room = window - min(MAX_RESERVED_TOKENS, window * 0.15)  # for the reply
        limit = room / self._undercount
        if self._too_long is not None:
            limit = min(limit, self._too_long * 0.7)
        return int(limit)

    def sending(self, tool_tokens: int) -> None:
        self._sent = self.size() + tool_tokens
        self._check(tool_tokens)

    def received(self, usage: TokenUsage) -> None:
        """Learn from what the provider counted. Never become less careful than our
        own count, and do not believe absurd numbers."""
        self.total_usage += usage
        if self._sent and usage.prompt_tokens:
            self._undercount = min(4.0, max(1.0, usage.prompt_tokens / self._sent))

    def refused(self) -> None:
        """The provider said the last request was too long, whatever we thought."""
        self._too_long = self._sent

    # ── Making room ───────────────────────────────────────

    def fits(self, tool_tokens: int) -> bool:
        return self.size() + tool_tokens <= self.limit()

    def free(self, tool_tokens: int) -> int:
        """The room for everything that can be shortened."""
        request = self._last(Kind.USER)
        fixed = self.system_prompt + (self._log[request].content if request >= 0 else "")
        return max(0, self.limit() - tool_tokens - self._count(fixed))

    def clear_old_results(self, tool_tokens: int) -> int:
        """Clear results the model has read long ago. Returns the tokens it saved."""
        free = self.free(tool_tokens)
        keep = min(KEEP_RESULT_TOKENS, free * 0.4)
        unread = self._unread_start()

        total = saved = until = 0
        for index in range(len(self._log) - 1, self.summarised - 1, -1):
            entry = self._log[index]
            if entry.kind is not Kind.RESULT or entry.from_user:
                continue
            if not self._max_chars(index):
                continue
            tokens = self._show(index)[1]
            total += tokens
            if index < unread and total > keep:
                until = max(until, index + 1)
                saved += tokens
        if not saved or saved < min(CLEAR_AT_LEAST_TOKENS, free * 0.2):
            return 0
        self._shorten(until, 0)
        return saved

    def find_cut(self, tool_tokens: int) -> int | None:
        """Up to where a summary could replace the log, if that is worth it."""
        free = self.free(tool_tokens)
        keep = min(KEEP_RECENT_TOKENS, free * 0.3)
        start = self.summarised

        # Never between a call and its result, never past a result still unread.
        cut, tokens, folded = None, 0, 0
        for index in range(len(self._log) - 1, start - 1, -1):
            entry = self._log[index]
            tokens += self._entry_tokens(index)
            if entry.kind not in {Kind.USER, Kind.NOTE, Kind.ASSISTANT}:
                continue
            if index > self._unread_start():
                continue
            if cut is None or tokens <= keep:
                cut, folded = index, tokens
        if cut is None:
            return None
        return cut if tokens - folded >= max(1_000, free * 0.2) else None

    def _entry_tokens(self, index: int) -> int:
        entry = self._log[index]
        if entry.kind is Kind.RESULT:
            return self._show(index)[1]
        if entry.kind in {Kind.SUMMARY, Kind.SHORTEN}:
            return 0
        # The current request stays anyway, so folding it away saves nothing.
        if index == self._last(Kind.USER):
            return 0
        calls = json.dumps(entry.calls) if entry.calls else ""
        return self._count(entry.content + calls)

    def shorten_results(self, tool_tokens: int) -> int:
        """Shorten all results equally until the request fits, or as far as it makes
        sense. Start and end stay, and a file has the rest. Returns the new limit."""
        max_chars = MAX_RESULT_CHARS
        until = len(self._log)
        while not self.fits(tool_tokens) and max_chars > MIN_RESULT_CHARS:
            max_chars = max(MIN_RESULT_CHARS, max_chars // 2)
            self._keep_files(until, max_chars)
            self._shorten(until, max_chars)
        return max_chars

    def _keep_files(self, until: int, max_chars: int) -> None:
        for index in range(self.summarised, until):
            entry = self._log[index]
            if entry.kind is Kind.RESULT and len(entry.content) > max_chars > 0:
                self.results.save(index, entry.content)

    # ── The rules ─────────────────────────────────────────

    def _check(self, tool_tokens: int) -> None:
        for problem in self.find_broken_rules():
            if self.strict:
                raise AssertionError(problem)
            logger.error(f"The request breaks a rule: {problem}")
        if not self.fits(tool_tokens):
            # Possible with a request that is itself too long. The provider decides.
            logger.info(f"A request of {self._sent} tokens, the limit is {self.limit()}")

    def find_broken_rules(self) -> list[str]:
        """What must hold for every request, whatever happened before."""
        messages = self.messages()
        problems = []

        waiting: list[str] = []
        for message in [*messages, {"role": "end"}]:
            if message["role"] == "tool" and message["tool_call_id"] in waiting:
                waiting.remove(message["tool_call_id"])
            elif message["role"] == "tool" or waiting:
                problems.append("calls and results do not match")
                break
            else:
                waiting = [call["id"] for call in message.get("tool_calls", [])]

        shown = {m["content"] for m in messages if m["role"] == "tool"}
        for index in range(self._unread_start(), len(self._log)):
            if self._log[index].kind is Kind.RESULT:
                if not self._max_chars(index) or self._show(index)[0] not in shown:
                    problems.append("a result is missing that the model never saw")

        request = self._last(Kind.USER)
        if request >= 0 and not any(
            self._log[request].content in m["content"]
            for m in messages
            if m["role"] == "user"
        ):
            problems.append("the current request is not complete")
        return problems

    # ── Saving ────────────────────────────────────────────

    def to_list(self) -> list[dict[str, Any]]:
        return [asdict(entry) for entry in self._log]

    def load(self, entries: list[dict[str, Any]]) -> None:
        self.clear()
        for values in entries:
            entry = Entry(**{**values, "kind": Kind(values["kind"])})
            self._log.append(entry)
            if entry.kind is Kind.SHORTEN:
                self._shortened.append(entry)
        for limit in {MAX_RESULT_CHARS, *(e.max_chars for e in self._shortened)}:
            self._keep_files(len(self._log), limit)
