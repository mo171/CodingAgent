import asyncio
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
        self._max_retries: int = 3
        self._supports_stream_usage: bool = True
        self.config = config

    def get_client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self.config.api_key,
                base_url=self.config.base_url,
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

        for attempt in range(self._max_retries + 1):
            # Once something was passed on, a retry would repeat it.
            started = False
            can_retry = attempt < self._max_retries

            try:
                async for event in respond(client, kwargs):
                    started = True
                    yield event
                return
            except RateLimitError as e:
                if can_retry and not started:
                    wait_time = 2**attempt
                    await asyncio.sleep(wait_time)
                else:
                    yield StreamEvent(
                        type=StreamEventType.ERROR,
                        error=f"Rate limit exceeded: {_describe(e)}",
                    )
                    return
            except APIConnectionError as e:
                if can_retry and not started:
                    wait_time = 2**attempt
                    await asyncio.sleep(wait_time)
                else:
                    yield StreamEvent(
                        type=StreamEventType.ERROR,
                        error=f"Connection error: {e}",
                    )
                    return
            except APIError as e:
                if (
                    can_retry
                    and not started
                    and self._rejects_stream_options(e, kwargs)
                ):
                    self._supports_stream_usage = False
                    del kwargs["stream_options"]
                    continue

                yield StreamEvent(
                    type=StreamEventType.ERROR,
                    error=f"API error: {_describe(e)}",
                )
                return
            except Exception as e:
                # For example the network library failing in the middle of a stream.
                yield StreamEvent(
                    type=StreamEventType.ERROR,
                    error=f"Request failed: {type(e).__name__}: {e}",
                )
                return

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
            usage=usage,
        )
