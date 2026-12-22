import json
from typing import Any, AsyncGenerator
import uuid
from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    AsyncOpenAI,
    RateLimitError,
)

from client.response import (
    StreamEventType,
    StreamEvent,
    TextDelta,
    TokenUsage,
    ToolCall,
    ToolCallDelta,
    parse_tool_call_arguments,
)
from client.stop import Stop, get_retry_after, read_error, read_finish_reason
from config.config import Config

MAX_DETAIL_CHARS = 300


def _parse_usage(usage: Any) -> TokenUsage:
    # Providers may leave out the cached-token details.
    details = getattr(usage, "prompt_tokens_details", None)
    cached_tokens = getattr(details, "cached_tokens", None) or 0

    return TokenUsage(
        prompt_tokens=usage.prompt_tokens or 0,
        completion_tokens=usage.completion_tokens or 0,
        total_tokens=usage.total_tokens or 0,
        cached_tokens=cached_tokens,
    )


def _describe(error: APIError) -> str:
    """The message of an error, and what the provider behind a service really said.

    OpenRouter only reports "Provider returned error" and puts the reason in here.
    """
    metadata = error.body.get("metadata") if isinstance(error.body, dict) else None
    raw = metadata.get("raw") if isinstance(metadata, dict) else None
    if not raw:
        return str(error)

    detail = raw
    if isinstance(raw, str):
        try:
            detail = json.loads(raw)
        except ValueError:
            pass
    while isinstance(detail, dict):
        reasons = [detail.get(key) for key in ("detail", "message", "error")]
        detail = next(filter(None, reasons), str(raw))

    text = str(detail)
    if len(text) > MAX_DETAIL_CHARS:
        text = text[:MAX_DETAIL_CHARS] + "..."
    return f"{error} ({metadata.get('provider_name') or 'provider'}: {text})"


class LLMClient:
    def __init__(self, config: Config) -> None:
        self._client: AsyncOpenAI | None = None
        self._supports_stream_usage: bool = True
        self._gives_reasons: bool = False
        self.config = config

    def get_client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self.config.api_key,
                base_url=self.config.base_url,
                # agent/run.py tries again. Two of them would multiply.
                max_retries=0,
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.close()
            self._client = None

    def _build_tools(self, tools: list[dict[str, Any]]):
        return [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get(
                        "parameters",
                        {
                            "type": "object",
                            "properties": {},
                        },
                    ),
                },
            }
            for tool in tools
        ]

    async def chat_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        stream: bool = True,
    ) -> AsyncGenerator[StreamEvent, None]:
        client = self.get_client()

        kwargs = {
            "model": self.config.model_name,
            "messages": messages,
            "stream": stream,
        }

        # Only sent when the user chose a value: some models reject it.
        if "temperature" in self.config.model.model_fields_set:
            kwargs["temperature"] = self.config.temperature

        # Without this, streamed responses carry no token usage, and the context
        # manager cannot tell when the window is filling up.
        if stream and self._supports_stream_usage:
            kwargs["stream_options"] = {"include_usage": True}

        if tools:
            kwargs["tools"] = self._build_tools(tools)
            kwargs["tool_choice"] = "auto"

        respond = self._stream_response if stream else self._non_stream_response

        # One request, one answer. Whether to try again is decided in agent/run.py.
        try:
            try:
                async for event in respond(client, kwargs):
                    yield event
            except APIError as e:
                # Rejected before anything arrived, and it works without this option.
                if not self._rejects_stream_options(e, kwargs):
                    raise
                self._supports_stream_usage = False
                del kwargs["stream_options"]
                async for event in respond(client, kwargs):
                    yield event
        except Exception as e:
            yield self._error_event(e)

    @staticmethod
    def _error_event(error: Exception) -> StreamEvent:
        if isinstance(error, RateLimitError):
            message = f"Rate limit exceeded: {_describe(error)}"
        elif isinstance(error, APIConnectionError):
            message = f"Connection error: {error}"
        elif isinstance(error, APIError):
            message = f"API error: {_describe(error)}"
        else:
            # For example the network library failing in the middle of a stream.
            message = f"Request failed: {type(error).__name__}: {error}"

        return StreamEvent(
            type=StreamEventType.ERROR,
            error=message,
            stop=read_error(error, message),
            retry_after=get_retry_after(error),
        )

    def _read_stop(self, reason: str | None, has_text: bool, has_calls: bool) -> Stop:
        if reason:
            self._gives_reasons = True
        elif not self._gives_reasons:
            # A provider that never says why it stopped. For any other, a missing
            # reason means that the reply broke off.
            reason = "stop"
        return read_finish_reason(reason, has_text, has_calls)

    def _rejects_stream_options(self, error: APIError, kwargs: dict[str, Any]) -> bool:
        return (
            "stream_options" in kwargs
            and isinstance(error, APIStatusError)
            and error.status_code in {400, 422}
            and "stream_options" in _describe(error)
        )

    async def _stream_response(
        self,
        client: AsyncOpenAI,
        kwargs: dict[str, Any],
    ) -> AsyncGenerator[StreamEvent, None]:
        response = await client.chat.completions.create(**kwargs)

        finish_reason: str | None = None
        has_text = False
        usage: TokenUsage | None = None
        tool_calls: list[dict[str, Any]] = []
        current_calls: dict[int | None, dict[str, Any]] = {}

        async for chunk in response:
            if hasattr(chunk, "usage") and chunk.usage:
                usage = _parse_usage(chunk.usage)

            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta

            if choice.finish_reason:
                finish_reason = choice.finish_reason

            if delta.content:
                has_text = True
                yield StreamEvent(
                    type=StreamEventType.TEXT_DELTA,
                    text_delta=TextDelta(delta.content),
                )

            if delta.tool_calls:
                for tool_call_delta in delta.tool_calls:
                    idx = tool_call_delta.index
                    function = tool_call_delta.function
                    tool_call = current_calls.get(idx)

                    # Some providers leave out the index, or send 0 for every
                    # call. Then a new id together with a name starts a new call.
                    if tool_call is None or (
                        tool_call["name"]
                        and tool_call_delta.id
                        and tool_call_delta.id != tool_call["id"]
                        and function
                        and function.name
                    ):
                        tool_call = {
                            "id": tool_call_delta.id or f"call_{uuid.uuid4().hex[:12]}",
                            "name": "",
                            "arguments": "",
                        }
                        tool_calls.append(tool_call)
                        current_calls[idx] = tool_call

                    # Arguments arrive in fragments spread over many chunks, so
                    # this part must run for every chunk, not only the first.
                    if not function:
                        continue

                    if function.name and not tool_call["name"]:
                        tool_call["name"] = function.name
                        yield StreamEvent(
                            type=StreamEventType.TOOL_CALL_START,
                            tool_call_delta=ToolCallDelta(
                                call_id=tool_call["id"],
                                name=function.name,
                            ),
                        )

                    if function.arguments:
                        tool_call["arguments"] += function.arguments
                        yield StreamEvent(
                            type=StreamEventType.TOOL_CALL_DELTA,
                            tool_call_delta=ToolCallDelta(
                                call_id=tool_call["id"],
                                name=tool_call["name"],
                                arguments_delta=function.arguments,
                            ),
                        )

        for tc in tool_calls:
            yield StreamEvent(
                type=StreamEventType.TOOL_CALL_COMPLETE,
                tool_call=ToolCall(
                    call_id=tc["id"],
                    name=tc["name"],
                    arguments=parse_tool_call_arguments(tc["arguments"]),
                ),
            )

        yield StreamEvent(
            type=StreamEventType.MESSAGE_COMPLETE,
            finish_reason=finish_reason,
            stop=self._read_stop(finish_reason, has_text, bool(tool_calls)),
            usage=usage,
        )

    async def _non_stream_response(
        self,
        client: AsyncOpenAI,
        kwargs: dict[str, Any],
    ) -> AsyncGenerator[StreamEvent, None]:
        response = await client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        message = choice.message

        text_delta = None
        if message.content:
            text_delta = TextDelta(content=message.content)

        for tc in message.tool_calls or []:
            yield StreamEvent(
                type=StreamEventType.TOOL_CALL_COMPLETE,
                tool_call=ToolCall(
                    call_id=tc.id,
                    name=tc.function.name,
                    arguments=parse_tool_call_arguments(tc.function.arguments),
                ),
            )

        usage = _parse_usage(response.usage) if response.usage else None

        yield StreamEvent(
            type=StreamEventType.MESSAGE_COMPLETE,
            text_delta=text_delta,
            finish_reason=choice.finish_reason,
            stop=self._read_stop(
                choice.finish_reason, bool(text_delta), bool(message.tool_calls)
            ),
            usage=usage,
        )
