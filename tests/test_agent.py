import asyncio
import json
from unittest import mock

import httpx
import openai

from agent.agent import Agent
from agent.events import AgentEventType
from client.llm_client import LLMClient
from tests.helpers import (
    AgentTestCase,
    FakeModel,
    full_response,
    text,
    tool_call,
    tool_fragment,
    usage,
)

REQUEST = httpx.Request("POST", "http://model.test")


def status_error(status: int, message: str, body=None) -> openai.APIStatusError:
    response = httpx.Response(status, request=REQUEST)
    return openai.APIStatusError(message, response=response, body=body)


def provider_error(raw) -> openai.APIStatusError:
    """OpenRouter puts what the provider really said into the metadata."""
    metadata = {"raw": raw, "provider_name": "Nvidia"}
    body = {"message": "Provider returned error", "metadata": metadata}
    return status_error(400, "Error code: 400 - Provider returned error", body)


class LoopTests(AgentTestCase):
    async def test_uses_a_tool_and_then_answers(self):
        (self.cwd / "a.txt").write_text("hello", encoding="utf-8")

        events, model, messages = await self.run_agent(
            [[tool_call("read_file", {"path": "a.txt"}), usage()], [text("Done")]]
        )

        self.assertEqual(
            [event.type.value for event in events],
            [
                "agent_start",
                "tool_call_start",
                "tool_call_complete",
                "text_delta",
                "text_complete",
                "agent_end",
            ],
        )
        self.assertEqual(
            [message["role"] for message in messages],
            ["system", "user", "assistant", "tool", "assistant"],
        )
        self.assertIn("hello", messages[3]["content"])

    async def test_tool_arguments_in_fragments_are_joined(self):
        (self.cwd / "a.txt").write_text("hello", encoding="utf-8")
        reply = [
            tool_fragment("", name="read_file", id="call_1"),
            tool_fragment('{"path": '),
            tool_fragment('"a.txt"}'),
        ]

        _, _, messages = await self.run_agent([reply, [text("Done")]])

        self.assertIn("hello", messages[3]["content"])

    async def test_parallel_calls_with_mixed_fragments(self):
        for name in ("a", "b"):
            (self.cwd / f"{name}.txt").write_text(f"file {name}", encoding="utf-8")
        reply = [
            tool_fragment("", name="read_file", id="one", index=0),
            tool_fragment("", name="read_file", id="two", index=1),
            tool_fragment('{"path": "b', index=1),
            tool_fragment('{"path": "a', index=0),
            tool_fragment('.txt"}', index=1),
            tool_fragment('.txt"}', index=0),
        ]

        _, _, messages = await self.run_agent([reply, [text("Done")]])

        self.assertEqual(
            [(m["tool_call_id"], m["content"].strip()[-6:]) for m in messages[3:5]],
            [("one", "file a"), ("two", "file b")],
        )

    async def test_parallel_calls_without_a_usable_index(self):
        for name in ("a", "b"):
            (self.cwd / f"{name}.txt").write_text(f"file {name}", encoding="utf-8")

        for index in (None, 0):
            with self.subTest(index=index):
                reply = [
                    tool_fragment('{"path":', name="read_file", id="one", index=index),
                    tool_fragment('"a.txt"}', index=index),
                    tool_fragment('{"path":', name="read_file", id="two", index=index),
                    tool_fragment('"b.txt"}', index=index),
                ]
                _, _, messages = await self.run_agent([reply, [text("Done")]])
                self.assertEqual(
                    [(m["tool_call_id"], m["content"][-6:]) for m in messages[3:5]],
                    [("one", "file a"), ("two", "file b")],
                )

    async def test_id_and_name_repeated_in_every_fragment(self):
        (self.cwd / "a.txt").write_text("file a", encoding="utf-8")
        reply = [
            tool_fragment('{"path":', name="read_file", id="one"),
            tool_fragment('"a.txt"}', name="read_file", id="one"),
        ]
        _, _, messages = await self.run_agent([reply, [text("Done")]])
        self.assertIn("file a", messages[3]["content"])
        self.assertEqual(len(messages), 5)

    async def test_tool_calls_are_replayed_as_json(self):
        arguments = {"path": "a.txt"}
        _, model, _ = await self.run_agent(
            [[tool_call("read_file", arguments)], [text("Done")]]
        )

        sent = model.requests[1]["messages"][2]["tool_calls"][0]["function"]
        self.assertEqual(json.loads(sent["arguments"]), arguments)

    async def test_missing_call_id_gets_one(self):
        _, _, messages = await self.run_agent(
            [[tool_call("list_dir", id=None)], [text("Done")]]
        )

        self.assertTrue(messages[3]["tool_call_id"])
        self.assertEqual(
            messages[2]["tool_calls"][0]["id"], messages[3]["tool_call_id"]
        )

    async def test_tool_without_output_still_sends_content(self):
        (self.cwd / "empty.txt").write_text("x", encoding="utf-8")
        _, model, _ = await self.run_agent(
            [[tool_call("shell", {"command": "cd ."})], [text("Done")]],
            callback=lambda confirmation: True,
        )

        self.assertEqual(model.requests[1]["messages"][3]["content"], "(no output)")

    async def test_every_message_sent_has_content_or_tool_calls(self):
        _, _, messages = await self.run_agent([[], [text("Done")]], "one", "two")

        for message in messages:
            self.assertTrue(message.get("content") or message.get("tool_calls"))

    async def test_unknown_tool_is_reported_to_the_model(self):
        _, _, messages = await self.run_agent(
            [[tool_call("no_such_tool")], [text("Done")]]
        )
        self.assertIn("Unknown tool", messages[3]["content"])

    async def test_broken_json_is_reported_and_the_tool_does_not_run(self):
        for arguments in ("{bad", "[1, 2]", "null"):
            with self.subTest(arguments):
                _, _, messages = await self.run_agent(
                    [[tool_call("list_dir", arguments)], [text("Done")]]
                )
                self.assertIn("must be a JSON object", messages[3]["content"])

    async def test_stops_after_max_turns(self):
        events, _, _ = await self.run_agent(
            [[tool_call("list_dir")]] * 2, config=self.config(max_turns=2)
        )
        self.assertIn("Maximum turns (2)", events[-2].data["error"])

    async def test_repetition_adds_a_warning(self):
        _, _, messages = await self.run_agent(
            [[tool_call("list_dir")]] * 3 + [[text("Done")]]
        )
        results = [m["content"] for m in messages if m["role"] == "tool"]
        self.assertEqual(["[Harness]" in r for r in results], [False, False, True])

    async def test_special_token_text_is_ordinary_text(self):
        (self.cwd / "a.txt").write_text("a <|endoftext|> b", encoding="utf-8")

        _, _, messages = await self.run_agent(
            [[tool_call("read_file", {"path": "a.txt"})], [text("Done")]],
            "what is <|endoftext|>?",
        )

        self.assertIn("<|endoftext|>", messages[3]["content"])

    async def test_interrupted_tool_call_gets_an_answer(self):
        model = FakeModel([[tool_call("list_dir")], [text("Done")]])

        async with Agent(self.config()) as agent:
            agent.session.client._client = model
            events = agent.run("first")
            async for event in events:
                if event.type == AgentEventType.TOOL_CALL_START:
                    break
            await events.aclose()

            async for _ in agent.run("second"):
                pass

        self.assertEqual(
            [message["role"] for message in model.requests[1]["messages"]],
            ["system", "user", "assistant", "tool", "user"],
        )


class ClientTests(AgentTestCase):
    async def test_usage_without_cache_details(self):
        events, _, _ = await self.run_agent([[text("Hi"), usage(details=False)]])
        self.assertEqual(events[-1].data["response"], "Hi")

    async def test_asks_for_usage(self):
        _, model, _ = await self.run_agent([[text("Hi")]])
        self.assertEqual(model.requests[0]["stream_options"], {"include_usage": True})

    async def test_provider_that_rejects_stream_options(self):
        rejected = status_error(400, "Unknown field: stream_options")
        events, model, _ = await self.run_agent(
            [rejected, [text("One")], [text("Two")]], "a", "b"
        )

        self.assertEqual(events[-1].data["response"], "Two")
        self.assertEqual(
            ["stream_options" in request for request in model.requests],
            [True, False, False],
        )

    async def test_provider_that_rejects_stream_options_in_the_details(self):
        rejected = provider_error('{"detail": "Unknown field: stream_options"}')
        events, _, _ = await self.run_agent([rejected, [text("One")]])
        self.assertEqual(events[-1].data["response"], "One")

    async def test_errors_include_what_the_provider_said(self):
        cases = {
            '{"title": "Bad Request", "detail": "DEGRADED"}': "(Nvidia: DEGRADED)",
            '{"error": {"message": "Too long"}}': "(Nvidia: Too long)",
            '{"error": "Too long"}': "(Nvidia: Too long)",
            '{"code": 7}': '(Nvidia: {"code": 7})',
            "plain text": "(Nvidia: plain text)",
            "[broken": "(Nvidia: [broken)",
            "[]": "(Nvidia: [])",
        }
        for raw, expected in cases.items():
            with self.subTest(raw):
                events, _, _ = await self.run_agent([provider_error(raw)])
                self.assertTrue(events[1].data["error"].endswith(expected))

    async def test_details_of_an_error_are_kept_short_or_left_out(self):
        events, _, _ = await self.run_agent([provider_error("x" * 5_000)])
        self.assertLess(len(events[1].data["error"]), 500)

        bodies = None, "text", {}, {"metadata": None}, {"metadata": {"raw": None}}
        for body in bodies:
            with self.subTest(body):
                events, _, _ = await self.run_agent([status_error(500, "down", body)])
                self.assertEqual(events[1].data["error"], "API error: down")

    async def test_temperature_is_sent_only_when_chosen(self):
        _, model, _ = await self.run_agent([[text("Hi")]])
        self.assertNotIn("temperature", model.requests[0])

        config = self.config(model={"temperature": 0})
        _, model, _ = await self.run_agent([[text("Hi")]], config=config)
        self.assertEqual(model.requests[0]["temperature"], 0)

    async def test_error_leaves_a_clean_history(self):
        events, _, messages = await self.run_agent([status_error(500, "down")])

        self.assertEqual(events[1].type, AgentEventType.AGENT_ERROR)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])

    async def test_retries_before_anything_was_shown(self):
        lost = openai.APIConnectionError(request=REQUEST)
        events, _, _ = await self.run_agent([lost, lost, [text("Hi")]])

        self.assertEqual(events[-1].data["response"], "Hi")
        waits = [call.args[0] for call in self.pause.call_args_list]
        for wait, shortest in zip(waits, [1, 2], strict=True):
            self.assertTrue(shortest <= wait <= shortest * 1.25, waits)

    async def test_does_not_repeat_text_after_a_lost_connection(self):
        for error in (
            openai.APIConnectionError(request=REQUEST),
            httpx.ReadError("connection reset"),
        ):
            with self.subTest(type(error).__name__):
                events, model, messages = await self.run_agent(
                    [[text("Hello "), error]]
                )
                self.assertEqual(len(model.requests), 1)
                self.assertEqual(messages[-1]["content"], "Hello ")
                self.assertIn("agent_error", [event.type for event in events])

    async def test_complete_response_includes_tool_calls(self):
        reply = full_response("text")
        reply.choices[0].message.tool_calls = [
            tool_call("list_dir").choices[0].delta.tool_calls[0]
        ]
        client = LLMClient(self.config())
        client._client = FakeModel([reply])

        events = [event async for event in client.chat_completion([], stream=False)]

        self.assertEqual(events[0].tool_call.name, "list_dir")
        self.assertEqual(events[1].text_delta.content, "text")


class SubagentTests(AgentTestCase):
    async def run_parent(self, replies, **options):
        model = FakeModel(replies)
        with mock.patch.object(LLMClient, "get_client", lambda client: model):
            _, _, messages = await self.run_agent([], "go", **options)
        return model, messages

    def delegate(self, name="codebase_investigator"):
        return [tool_call(f"subagent_{name}", {"goal": "look"})]

    async def test_child_has_its_own_context_and_fewer_tools(self):
        model, messages = await self.run_parent(
            [self.delegate(), [text("Found it")], [text("Done")]]
        )

        child = model.requests[1]
        self.assertEqual(len(child["messages"]), 2)
        self.assertEqual(
            {tool["function"]["name"] for tool in child["tools"]},
            {"read_file", "grep", "glob", "list_dir", "code_outline"},
        )
        self.assertIn("Found it", messages[3]["content"])

    async def test_child_cannot_use_a_tool_it_was_not_given(self):
        (self.cwd / "a.txt").write_text("original", encoding="utf-8")
        write = tool_call("write_file", {"path": "a.txt", "content": "changed"})

        await self.run_parent(
            [self.delegate(), [write], [text("Child")], [text("Done")]],
            callback=lambda confirmation: True,
        )

        self.assertEqual((self.cwd / "a.txt").read_text(encoding="utf-8"), "original")

    async def test_child_never_gets_more_tools_than_its_parent(self):
        config = self.config(
            allowed_tools=["read_file", "subagent_codebase_investigator"]
        )
        model, _ = await self.run_parent(
            [self.delegate(), [text("Child")], [text("Done")]], config=config
        )

        names = [tool["function"]["name"] for tool in model.requests[1]["tools"]]
        self.assertEqual(names, ["read_file"])
        self.assertEqual(config.max_turns, 100)

    async def mcp_servers_started_by_child(self, **definition) -> list[str]:
        from tools import subagents

        started = []

        class FakeServer:
            def __init__(self, name, config, cwd):
                self.name, self.config, self.tools = name, config, []
                self.status = None

            async def connect(self):
                started.append(self.name)

            async def disconnect(self):
                pass

        server = {"command": "unused"}
        config = self.config(mcp_servers={"docs": server, "web": server})
        tool = subagents.SubagentTool(
            config, subagents.SubagentDefinition("child", "", "", **definition)
        )
        model = FakeModel([[text("Done")]])

        with (
            mock.patch("tools.mcp.mcp_manager.MCPClient", FakeServer),
            mock.patch.object(LLMClient, "get_client", lambda client: model),
        ):
            await tool.execute(subagents.ToolInvocation({"goal": "x"}, self.cwd))

        self.assertEqual(set(config.mcp_servers), {"docs", "web"})
        return sorted(started)

    async def test_child_starts_only_the_mcp_servers_it_may_use(self):
        cases = {
            "none": (["read_file", "grep"], []),
            "one": (["read_file", "docs__search"], ["docs"]),
            "no limit": (None, ["docs", "web"]),
        }
        for name, (allowed_tools, expected) in cases.items():
            with self.subTest(name):
                started = await self.mcp_servers_started_by_child(
                    allowed_tools=allowed_tools
                )
                self.assertEqual(started, expected)

    async def test_a_child_that_hangs_is_stopped(self):
        from tools import subagents

        async def hang(*args, **kwargs):
            await asyncio.sleep(60)
            yield

        definition = subagents.SubagentDefinition("slow", "", "", timeout_seconds=0.2)
        tool = subagents.SubagentTool(self.config(), definition)
        invocation = subagents.ToolInvocation({"goal": "x"}, self.cwd)

        with mock.patch.object(LLMClient, "chat_completion", hang):
            result = await asyncio.wait_for(tool.execute(invocation), 10)

        self.assertFalse(result.success)
        self.assertIn("timed out", result.error)
