# 04 · The LLM client and streaming

**You will learn:** how a chat API works, how streaming works, how tool calls arrive in pieces, how
to retry safely, and how `client/` does each of these.

---

## Part 1: The idea

### The model has no memory
Each API call is independent. You send the whole conversation every time, and you get one reply. All
"memory" in an agent is your program choosing what to send again.

### A message list

| Role | Written by | Purpose |
|---|---|---|
| `system` | the developer | Rules, identity, environment |
| `user` | the person (or your program) | Requests |
| `assistant` | the model | Text, and any tool requests |
| `tool` | your program | The result of one tool request, linked by `tool_call_id` |

### What a tool request looks like
The model does not run anything. It sends back a structured wish:
```json
{"role": "assistant",
 "tool_calls": [{"id": "call_1", "type": "function",
                 "function": {"name": "read_file", "arguments": "{\"path\": \"config.py\"}"}}]}
```
Note that **`arguments` is a string containing JSON**, not an object. Your program answers with:
```json
{"role": "tool", "tool_call_id": "call_1", "content": "     1|from enum import Enum ..."}
```
Every request needs exactly one matching answer before the next model call.

### Streaming
Without it, you stare at nothing until the full answer is ready. With it, the server sends small
pieces over one open connection (**server-sent events**). What matters to a person is the *time to
the first word*, and streaming makes that short.

The price is assembly. Text pieces can be printed as they come. But a tool call's arguments arrive
**in fragments**, and half a JSON string is useless:
```
chunk 1: index=0  id="call_1"  name="read_file"  arguments=""
chunk 2: index=0                                 arguments="{\"path\": "
chunk 3: index=0                                 arguments="\"config.py\"}"
```
Only the first chunk has the id and name. So you group by `index`, add the strings together, and
parse once at the end.

---

## Part 2: How this repo does it

### One client, created when needed
[`client/llm_client.py:23-29`](../client/llm_client.py#L23-L29). `AsyncOpenAI` is built on the first call and then reused, which keeps
the network connection open between turns. `base_url` is what makes "any provider" true: anything
that copies OpenAI's chat format works.

### Building the request
[`client/llm_client.py:63-71`](../client/llm_client.py#L63-L71):
```python
kwargs = {"model": ..., "messages": messages, "stream": stream}
if tools:
    kwargs["tools"] = self._build_tools(tools)
    kwargs["tool_choice"] = "auto"
```
`tool_choice: "auto"` lets the model decide whether to use a tool. `"none"` forbids tools, and
`"required"` forces one.

Two things are **missing**, and both were verified by looking at the real request:
- `temperature` is never sent. Setting it in `config.toml` has no effect (B14).
- `stream_options: {"include_usage": true}` is never sent. OpenAI only reports token usage for a
  stream if you ask. Without usage, compaction can never trigger (B15).

### From chunks to events
[`client/llm_client.py:120-194`](../client/llm_client.py#L120-L194), in order:

| Lines | Does |
|---|---|
| [`client/llm_client.py:121-127`](../client/llm_client.py#L121-L127) | If the chunk carries usage, record it. Crashes if the provider leaves out the cached-token details (B12). |
| [`client/llm_client.py:129-130`](../client/llm_client.py#L129-L130) | Skip chunks with no `choices`. The usage chunk has none, so `choices[0]` would fail. |
| [`client/llm_client.py:138-142`](../client/llm_client.py#L138-L142) | Text: pass on at once as `TEXT_DELTA`. |
| [`client/llm_client.py:144-178`](../client/llm_client.py#L144-L178) | Tool fragments: collect in a dictionary keyed by `index`. |
| [`client/llm_client.py:180-188`](../client/llm_client.py#L180-L188) | The stream is over: emit one `TOOL_CALL_COMPLETE` per collected call, with parsed arguments. |
| [`client/llm_client.py:190-194`](../client/llm_client.py#L190-L194) | Always finish with `MESSAGE_COMPLETE`, carrying usage. |

### The most important bug in the repo
Look at the indentation of [`client/llm_client.py:155-178`](../client/llm_client.py#L155-L178). It sits **inside**
`if idx not in tool_calls:`, so it runs only for the *first* fragment of each call. Later fragments
are thrown away.

Verified with the three chunks shown in Part 1: the tool receives `{}` and answers
`Error: Invalid parameters: Parameter 'path': Field required`.

Why does it seem to work? Some providers send the whole tool call in one chunk. Then the first
fragment is the only one. Switch to a provider that sends fragments, as OpenAI does, and every tool
call fails. **The fix is one level of dedent** (B2). This is a superb interview story: *a bug that
depends on who you talk to.*

### Parsing arguments defensively
[`client/response.py:81-88`](../client/response.py#L81-L88). Empty text becomes `{}`. Broken JSON becomes
`{"raw_arguments": "..."}` rather than an exception. That dictionary then fails validation, the model
reads the error, and it can try again. **A model mistake should become a message to the model, not a
crash.**

### Retries
[`client/llm_client.py:73-107`](../client/llm_client.py#L73-L107):

| Error | Action |
|---|---|
| `RateLimitError` (429) | Wait 1, 2, 4 seconds, then give up with an `ERROR` event |
| `APIConnectionError` | Same |
| Any other `APIError` | No retry: emit `ERROR` at once |

That is 4 attempts in total: 1 try plus `_max_retries = 3`. The order of the `except` lines matters.
The first two are subclasses of `APIError`, so they must come first.

Errors leave as **events**, not exceptions. The loop handles failure in the same place as success.

**The hole:** retrying is only safe if nothing was shown yet. If the connection drops halfway, the
retry starts again from the beginning. Verified: the history ended up holding
`"Hello Hello world"` (B20).

### The non-streaming path
[`client/llm_client.py:196-234`](../client/llm_client.py#L196-L234) is used by compaction only. It returns a single `MESSAGE_COMPLETE`
with the text attached. It also builds a list of tool calls and never returns it (B36), which is
harmless because compaction sends no tools.

### Events produced but not used
`TOOL_CALL_START` and `TOOL_CALL_DELTA` are emitted here and ignored by the agent, which waits for
`TOOL_CALL_COMPLETE`. They are the hook for a future "preparing edit…" display.

---

## Part 3: Change it yourself

| I want to… | Do this |
|---|---|
| Use another provider | `.env`: `BASE_URL`, `API_KEY`, `MODEL`. No code. |
| Limit reply length | Add `"max_tokens": 4096` to `kwargs` at [`client/llm_client.py:63`](../client/llm_client.py#L63) |
| Make temperature work | Fix B14: the setter, and add it to `kwargs` |
| Retry server errors too | Add `InternalServerError` to the imports and an `except` before `APIError` |
| Avoid everyone retrying together | Add jitter: `wait_time = 2**attempt + random.random()` |
| Support a provider with a different format | New client class with the same `chat_completion` signature, yielding the same `StreamEvent`s. Swap it at [`agent/session.py:21`](../agent/session.py#L21). |

---

## Part 4: Interview questions

**Why stream if the agent needs the full message anyway?** For the person watching. The loop collects
text and shows it at the same time.

**Why key tool calls by `index` and not by `id`?** Only the first fragment has the id. Parallel calls
can also be interleaved, and `index` tells them apart.

**What is `finish_reason`?** Why the model stopped: `stop`, `length` (cut off), `tool_calls`, or
`content_filter`. This repo records it but does not act on it. A good improvement is to warn on
`length`.

**How would you test this without paying?** The client is injected, so replace
`session.client._client` with an object whose `create` returns a scripted list of chunks. That is how
every claim in these notes was checked.

## Recall check
1. Which lines must be dedented to fix fragmented arguments?
2. Why is `if not chunk.choices: continue` necessary?
3. How many attempts are made in total, and how long are the waits?
4. What does the model see when it sends broken JSON?

<details><summary>Answers</summary>

1. [`client/llm_client.py:155-178`](../client/llm_client.py#L155-L178), one level.
2. The usage chunk has an empty `choices` list.
3. Four attempts, waiting 1, 2 and 4 seconds.
4. A tool message: `Error: Invalid parameters: …`.
</details>

**Sources:** [OpenAI streaming events reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events) ·
[OpenAI on usage in streams](https://community.openai.com/t/usage-stats-now-available-when-using-streaming-with-the-chat-completions-api-or-completions-api/738156)
