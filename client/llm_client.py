import asyncio
from typing import Any, AsyncGenerator
from openai import APIConnectionError, AsyncOpenAI, RateLimitError
from client.response import StreamEventType, StreamEvent, TextDelta, TokenUsage
from config import API_KEY, BASE_URL, MODEL

class LLMClient:
    def __init__(self) -> None:
         self._client : AsyncOpenAI | None = None
         self._max_retries: int = 3

    def get_client(self) -> AsyncOpenAI:
         if self._client is None:
              self._client = AsyncOpenAI(
                   api_key=API_KEY,
                   base_url=BASE_URL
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
                        "parameters": tool.get("parameters", {"type": "object", "properties": {}, })
                   }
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
          "model": MODEL,
          "messages": messages,
          "stream": stream,
          # "tools":
     }
     
     if tools:
          kwargs["tools"] = tools
          
     for attempt in range(self._max_retries + 1):    
         try:
               
               if stream:
                    async for event in self._stream_response(client, kwargs):
                         yield event
               else:
                    event = await self._non_stream_response(client, kwargs)
                    yield event

               return
         except RateLimitError as e:
              if attempt < self._max_retries:
                   wait_time = 2**attempt
                   await asyncio.sleep(wait_time)
              else: 
                   yield StreamEvent(
                        type=StreamEventType.ERROR,
                        error=f"Rate limit exceed: {e}",
                   )
                   return
         except APIConnectionError as e:
              if attempt < self._max_retries:
                   wait_time = 2**attempt
                   await asyncio.sleep(wait_time)
              else:
                   yield StreamEvent(
                        type=StreamEventType.ERROR,
                        error=f"API error : {e}",
                   )
                   return
              
                   
              

    async def _stream_response(
              self,
              client: AsyncOpenAI,
              kwargs: dict[str, Any],
     ) -> AsyncGenerator[StreamEvent, None]:
         response = await client.chat.completions.create(**kwargs)
         
         finish_reason: str | None = None
         usage: TokenUsage | None = None

         async for chunk in response:
              if hasattr(chunk, "usage") and chunk.usage:
                   prompt_tokens_details = chunk.usage.prompt_tokens_details
                   usage = TokenUsage(
                                  prompt_tokens= chunk.usage.prompt_tokens,
                                  completion_tokens=chunk.usage.completion_tokens,
                                  total_tokens=chunk.usage.total_tokens,
                                  cached_tokens=(
                                       prompt_tokens_details.cached_tokens
                                       if prompt_tokens_details and prompt_tokens_details.cached_tokens is not None
                                       else 0
                                  )
                             )
                    
              if not chunk.choices:
                   continue 
              
              choice = chunk.choices[0]
              delta = choice.delta 
              
              if choice.finish_reason:
                   finish_reason = choice.finish_reason
                   
              if delta.content:
                   yield StreamEvent(
                         type=StreamEventType.TEXT_DELTA,
                         text_delta=TextDelta(delta.content)
                   )
                   
               if delta.tool_calls:
                    for tool_call_delta in delta.tool_calls:
                         idx = tool_call_delta.index
                         
                         if idx not in tool_calls:
                              tool_calls[idx] = {
                                   "id": tool_call_delta.id or "",
                                   "name": "",
                                   "arguments": ""
                              }
                   
         yield StreamEvent(
               type=StreamEventType.MESSAGE_COMPLETE,
               finish_reason=finish_reason,
               usage=usage
          )
                   
              

      

    async def _non_stream_response(self, client: AsyncOpenAI, kwargs: dict[str, Any]) -> StreamEvent:
        response = await client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        message = choice.message

        text_delta = None
        if message.content:
             text_delta = TextDelta(content=message.content)

        usage = None
        if response.usage:
          prompt_tokens_details = response.usage.prompt_tokens_details
          usage = TokenUsage(
               prompt_tokens= response.usage.prompt_tokens,
               completion_tokens=response.usage.completion_tokens,
               total_tokens=response.usage.total_tokens,
               cached_tokens=(
                    prompt_tokens_details.cached_tokens
                    if prompt_tokens_details and prompt_tokens_details.cached_tokens is not None
                    else 0
               )
          )

        return StreamEvent(
             type = StreamEventType.MESSAGE_COMPLETE,
             text_delta = text_delta,
             finish_reason = choice.finish_reason,
             usage=usage
        )
       
          


  
         
         

             