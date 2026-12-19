from datetime import datetime
import json
from typing import Any
from client.response import TokenUsage
from config.config import Config
from prompts.system import get_system_prompt
from dataclasses import dataclass, field

from tools.base import Tool
from utils.text import count_tokens


@dataclass
class MessageItem:
    role: str
    content: str
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    token_count: int | None = None
    pruned_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"role": self.role}

        if self.tool_call_id:
            result["tool_call_id"] = self.tool_call_id

        if self.tool_calls:
            result["tool_calls"] = self.tool_calls

        # A tool message without content is rejected by the API. Only an
        # assistant message that just calls tools may leave it out.
        if self.content or not self.tool_calls:
            result["content"] = self.content

        return result


class ContextManager:
    PRUNE_PROTECT_TOKENS = 40_000
    PRUNE_MINIMUM_TOKENS = 20_000

    def __init__(
        self,
        config: Config,
        user_memory: str | None,
        tools: list[Tool] | None,
    ) -> None:
        self._system_prompt = get_system_prompt(config, user_memory, tools)
        self.config = config
        self._model_name = self.config.model_name
        self._messages: list[MessageItem] = []
        self._latest_usage = TokenUsage()
        self.total_usage = TokenUsage()

    @property
    def message_count(self) -> int:
        return len(self._messages)

    def add_user_message(self, content: str) -> None:
        item = MessageItem(
            role="user",
            content=content,
            token_count=count_tokens(
                content,
                self._model_name,
            ),
        )

        self._messages.append(item)

    def add_assistant_message(
        self,
        content: str | None,
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> None:
        counted_text = content or ""
        if tool_calls:
            counted_text += json.dumps(tool_calls)

        item = MessageItem(
            role="assistant",
            content=content or "",
            token_count=count_tokens(
                counted_text,
                self._model_name,
            ),
            tool_calls=tool_calls or [],
        )

        self._messages.append(item)

    def add_tool_result(self, tool_call_id: str, content: str) -> None:
        item = MessageItem(
            role="tool",
            content=content,
            tool_call_id=tool_call_id,
            token_count=count_tokens(content, self._model_name),
        )

        self._messages.append(item)

    def close_open_tool_calls(self) -> int:
        """Answer tool calls that never got a result, for example after Ctrl+C.

        The API rejects a history in which a requested tool call has no result.
        """
        closed = 0

        for index in range(len(self._messages) - 1, -1, -1):
            # Results always come directly after the request. Look only there:
            # some providers use the same ids again in a later turn.
            position = index + 1
            answered = set()
            while (
                position < len(self._messages)
                and self._messages[position].role == "tool"
            ):
                answered.add(self._messages[position].tool_call_id)
                position += 1

            missing = [
                tool_call["id"]
                for tool_call in self._messages[index].tool_calls
                if tool_call["id"] not in answered
            ]
            if not missing:
                continue

            content = "Tool call was interrupted before it finished."
            self._messages[position:position] = [
                MessageItem(
                    role="tool",
                    content=content,
                    tool_call_id=tool_call_id,
                    token_count=count_tokens(content, self._model_name),
                )
                for tool_call_id in missing
            ]
            closed += len(missing)

        return closed

    def get_messages(self) -> list[dict[str, Any]]:
        messages = []

        if self._system_prompt:
            messages.append(
                {
                    "role": "system",
                    "content": self._system_prompt,
                }
            )

        for item in self._messages:
            messages.append(item.to_dict())

        return messages

    def needs_compression(self) -> bool:
        context_limit = self.config.model.context_window
        # Some providers never report usage: fall back to our own count.
        current_tokens = self._latest_usage.total_tokens or self._estimate_tokens()

        return current_tokens > (context_limit * 0.8)

    def _estimate_tokens(self) -> int:
        return count_tokens(self._system_prompt, self._model_name) + sum(
            msg.token_count or 0 for msg in self._messages
        )

    def set_latest_usage(self, usage: TokenUsage):
        self._latest_usage = usage

    def add_usage(self, usage: TokenUsage):
        self.total_usage += usage

    def replace_with_summary(self, summary: str) -> None:
        # The user may have just asked something. Keep it word for word: the
        # summary alone could lose it.
        last_message = self._messages[-1] if self._messages else None
        pending_message = (
            last_message if last_message and last_message.role == "user" else None
        )

        self._messages = []
        self._latest_usage = TokenUsage()

        continuation_content = f"""# Context Restoration (Previous Session Compacted)

The previous conversation was compacted due to context length limits. Below is a detailed summary of the work done so far.

**CRITICAL: Actions listed under "COMPLETED ACTIONS" are already done. DO NOT repeat them.**

---

{summary}

---

Resume work from where we left off. Focus ONLY on the remaining tasks."""

        summary_item = MessageItem(
            role="user",
            content=continuation_content,
            token_count=count_tokens(continuation_content, self._model_name),
        )
        self._messages.append(summary_item)

        ack_content = """I've reviewed the context from the previous session. I understand:
- The original goal and what was requested
- Which actions are ALREADY COMPLETED (I will NOT repeat these)
- The current state of the project
- What still needs to be done

I'll continue with the REMAINING tasks only, starting from where we left off."""
        ack_item = MessageItem(
            role="assistant",
            content=ack_content,
            token_count=count_tokens(ack_content, self._model_name),
        )
        self._messages.append(ack_item)

        if pending_message:
            self._messages.append(pending_message)
            return

        continue_content = (
            "Continue with the REMAINING work only. Do NOT repeat any completed actions. "
            "Proceed with the next step as described in the context above."
        )

        continue_item = MessageItem(
            role="user",
            content=continue_content,
            token_count=count_tokens(continue_content, self._model_name),
        )
        self._messages.append(continue_item)

    def prune_tool_outputs(self) -> int:
        total_tokens = 0
        pruned_tokens = 0
        to_prune: list[MessageItem] = []
        # Results after the last assistant message are new: the model asked for
        # them and has not read them yet.
        seen_by_model = False

        for msg in reversed(self._messages):
            if msg.role == "assistant":
                seen_by_model = True

            if msg.role == "tool" and msg.tool_call_id:
                if msg.pruned_at:
                    break

                tokens = msg.token_count or count_tokens(msg.content, self._model_name)
                total_tokens += tokens

                if seen_by_model and total_tokens > self.PRUNE_PROTECT_TOKENS:
                    pruned_tokens += tokens
                    to_prune.append(msg)

        if pruned_tokens < self.PRUNE_MINIMUM_TOKENS:
            return 0

        pruned_count = 0

        for msg in to_prune:
            msg.content = "[Old tool result content cleared]"
            msg.token_count = count_tokens(msg.content, self._model_name)
            msg.pruned_at = datetime.now()
            pruned_count += 1

        return pruned_count

    def clear(self) -> None:
        self._messages = []
        self._latest_usage = TokenUsage()
