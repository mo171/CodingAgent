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
[`client/llm_client.py:73-79`](../client/llm_client.py#L73-L79). `AsyncOpenAI` is built on the first call and then reused, which keeps
the network connection open between turns. `base_url` is what makes "any provider" true: anything
that copies OpenAI's chat format works.

### Building the request
[`client/llm_client.py:113-130`](../client/llm_client.py#L113-L130):
```python
kwargs = {"model": ..., "messages": messages, "stream": stream}
if tools:
    kwargs["tools"] = self._build_tools(tools)
    kwargs["tool_choice"] = "auto"
```
`tool_choice: "auto"` lets the model decide whether to use a tool. `"none"` forbids tools, and
`"required"` forces one.

Two more values depend on the situation:
- **`temperature`** is sent only if you set one ([`client/llm_client.py:120`](../client/llm_client.py#L120)). Some models reject the field, so the
  client does not force a default on them.
- **`stream_options: {"include_usage": true}`** asks for token usage in a stream
  ([`client/llm_client.py:126`](../client/llm_client.py#L126)). Without it, OpenAI reports none, and compaction would not know when to start. If a
  provider rejects the field, the client notices, removes it, and tries again
  ([`client/llm_client.py:187`](../client/llm_client.py#L187)).

### From chunks to events
[`client/llm_client.py:207-289`](../client/llm_client.py#L207-L289), in order:

| Lines | Does |
|---|---|
| [`client/llm_client.py:208-209`](../client/llm_client.py#L208-L209) | If the chunk carries usage, record it. `_parse_usage` accepts providers that leave out the cached-token details. |
| [`client/llm_client.py:211-212`](../client/llm_client.py#L211-L212) | Skip chunks with no `choices`. The usage chunk has none, so `choices[0]` would fail. |
| [`client/llm_client.py:220-224`](../client/llm_client.py#L220-L224) | Text: pass on at once as `TEXT_DELTA`. |
| [`client/llm_client.py:226-273`](../client/llm_client.py#L226-L273) | Tool fragments: find the call they belong to by `index`, and add to it. |
| [`client/llm_client.py:275-283`](../client/llm_client.py#L275-L283) | The stream is over: emit one `TOOL_CALL_COMPLETE` per collected call, with parsed arguments. |
| [`client/llm_client.py:285-289`](../client/llm_client.py#L285-L289) | Always finish with `MESSAGE_COMPLETE`, carrying usage. |

### The best bug story in the repo
Look at [`client/llm_client.py:249`](../client/llm_client.py#L249). The code below that comment must run for **every** fragment. Until 15 Dec 2026 it
was indented one level too far, inside `if idx not in tool_calls:`. So it ran only for the *first* fragment,
and the rest were thrown away.

With the three chunks shown in Part 1, the tool received `{}` and answered
`Error: Invalid parameters: Parameter 'path': Field required`.

Why did it seem to work? Some providers send the whole tool call in one chunk. Then the first fragment is the
only one. With a provider that sends fragments, as OpenAI does, every tool call failed. **The fix was one
level of indentation** (B2). Tell it as: *a bug that depended on who you talked to.* Two tests protect it now:
`test_tool_arguments_in_fragments_are_joined` and `test_parallel_calls_with_mixed_fragments`.

### Parsing arguments defensively
[`client/response.py:85-97`](../client/response.py#L85-L97). Empty text becomes `{}`. Broken JSON, or JSON that is not an object, becomes
`{"raw_arguments": "..."}` rather than an exception. The registry looks for that key
([`tools/registry.py:82`](../tools/registry.py#L82)) and answers *"Arguments must be a JSON object"*. The model reads that and can try
again. **A model mistake should become a message to the model, not a crash.**

### Errors and retries
The client makes **one** request. It does not try again. It names the problem (`Stop`, in [`client/stop.py`](../client/stop.py)) and sends
an `ERROR` event. Whether to try again is decided in [`agent/run.py`](../agent/run.py), together with everything else that can go wrong.

| Problem | `Stop` | What the run does |
|---|---|---|
| 429, 408, 5xx, lost connection, an error inside the stream | `RETRYABLE` | Waits 1, 2, 4 seconds and a little more, or as long as `Retry-After` says |
| 401, 403 | `AUTH` | Fails |
| Longer than the context window | `OVERFLOW` | Fails |
| Everything else | `FAILED` | Fails |

**Why not two layers of retries?** The OpenAI library tries again by itself, twice. With 4 attempts here that made up to
12 requests for one. Its own retries are now off (`max_retries=0`).

**When not to retry:** once something was shown. A retry starts from the beginning, so the screen and the history
would hold `"Hello Hello world"` (B20).

**When the provider gives no finish reason:** if it gave one before, the reply broke off and is continued. If it never
does, the reply is taken as it is.

### The non-streaming path
[`client/llm_client.py:291-321`](../client/llm_client.py#L291-L321) is used by compaction only. It yields one `TOOL_CALL_COMPLETE` per tool
call, and then a `MESSAGE_COMPLETE` with the text attached.

### Events produced but not used
`TOOL_CALL_START` and `TOOL_CALL_DELTA` are emitted here and ignored by the agent, which waits for
`TOOL_CALL_COMPLETE`. They are the hook for a future "preparing edit…" display.

---

## Part 3: Change it yourself

| I want to… | Do this |
|---|---|
| Use another provider | `[model]` `name`, `base_url`, `api_key` in `config.toml`. No code. |
| Limit reply length | Add `"max_tokens": 4096` to `kwargs` at [`client/llm_client.py:113`](../client/llm_client.py#L113) |
| Choose a temperature | `[model]` `temperature = 0` in `config.toml`. No code. |
| Change which errors are tried again | `read_error` in `client/stop.py` |
| Support a provider with a different format | New client class with the same `chat_completion` signature, yielding the same `StreamEvent`s. Swap it at [`agent/session.py:20`](../agent/session.py#L20). |

---

## Part 4: Interview questions
\
**Why stream if the agent needs the full message anyway?** For the person watching. The loop collects
text and shows it at the same time.

**Why key tool calls by `index` and not by `id`?** Only the first fragment has the id. Parallel calls
can also be interleaved, and `index` tells them apart. Some providers leave the index out or always send 0, so
here a new id that comes with a name also starts a new call.

**What is `finish_reason`?** Why the model stopped: `stop`, `length` (cut off), `tool_calls`, or
`content_filter`. This repo records it but does not act on it. A good improvement is to warn on
`length`.

**How would you test this without paying?** The client is injected, so replace
`session.client._client` with an object whose `create` returns a scripted list of chunks. See `FakeModel` in
`tests/helpers.py`.

## Recall check
1. Why must the code that adds arguments run for every chunk?
2. Why is `if not chunk.choices: continue` necessary?
3. How many attempts are made in total, and how long are the waits?
4. What does the model see when it sends broken JSON?

<details><summary>Answers</summary>

1. Only the first chunk holds the name. The argument text is spread over all of them.
2. The usage chunk has an empty `choices` list.
3. Four attempts, waiting 1, 2 and 4 seconds.
4. A tool message: `Invalid parameters: Arguments must be a JSON object, got: …`.
</details>

**Sources:** [OpenAI streaming events reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events) ·
[OpenAI on usage in streams](https://community.openai.com/t/usage-stats-now-available-when-using-streaming-with-the-chat-completions-api-or-completions-api/738156)
