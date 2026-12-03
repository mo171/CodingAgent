from typing import Any
from openai import AsyncOpenAI
from config import API_KEY, BASE_URL, MODEL

class LLMClient:
    def __init__(self) -> None:
         self._client : AsyncOpenAI | None = None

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

    async def chat_completion(
              self,
              messages: list[dict[str, Any]],
              stream: bool = True,
    ):
         client = self.get_client()

         kwargs = {
              "model": MODEL,
              "messages": messages,
              "stream": stream,
         }
         if stream:
              self._stream_response()
         else:
              await self._non_stream_response(client, kwargs)

    async def _stream_response(self):
          pass

    async def _non_stream_response(self, client: AsyncOpenAI, kwargs: dict[str, Any]):
        response = await client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        message = choice.message

        text = None
        if message.content:
             text = s
             
         
         

             