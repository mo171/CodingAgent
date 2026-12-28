"""The real agent, its real trace and the real gateway, with a scripted model behind them.

The other tests write the files themselves. This one notices when the agent or the
gateway starts to write something else than the monitor expects.
"""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading

from agent.agent import Agent
from config.config import ApprovalPolicy, ModelConfig
from evals.gateway import Gateway
from evals.monitor.clock import Clock
from evals.monitor.trial import TrialView
from tests.helpers import AgentTestCase

PYTHON = f'"{Path(sys.executable).as_posix()}"'
GOAL = "Find out where the function add is defined"
TRY = f"{PYTHON} -c \"import calc; print(calc.add(2, 3))\""


def answer(request: dict) -> tuple[str, list[tuple[str, dict]]]:
    """What a model would do: each agent is told apart by what it was asked."""
    messages = request["messages"]
    first = next(m["content"] for m in messages if m["role"] == "user")
    done = sum(m["role"] == "tool" for m in messages)
    if first.startswith("Somebody else changed"):
        case = {"command": TRY, "case": "2 and 3 give 5", "expect": ["5"]}
        return ("", [("shell", case)]) if done == 0 else ("WORKS", [])
    if first.startswith("You are a specialized sub-agent"):
        return ("", [("grep", {"pattern": "def add"})]) if done == 0 else ("In calc.py", [])
    steps = [
        ("Two looks first.", [("read_file", {"path": "calc.py"}), ("list_dir", {"path": "."})]),
        ("", [("subagent_codebase_investigator", {"goal": GOAL})]),
        ("", [("edit", {"path": "calc.py", "old_string": "a * b", "new_string": "a + b"})]),
        ("add adds now.", []),
    ]
    return steps[{0: 0, 2: 1, 3: 2, 4: 3}[done]]


class Provider:
    def __enter__(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                said, calls = answer(request)
                number = len(request["messages"])
                made = [
                    {
                        "index": index,
                        "id": f"call_{number}_{index}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                    for index, (name, arguments) in enumerate(calls)
                ]
                delta = {"role": "assistant", "content": said} | ({"tool_calls": made} if made else {})
                usage = {"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 55}
                reason = "tool_calls" if made else "stop"
                chunks = [
                    {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
                    {"choices": [], "usage": usage},
                ]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in chunks:
                    chunk = {"id": "x", "object": "chat.completion.chunk", "model": "m", **chunk}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        run = {"poll_interval": 0.02}
        threading.Thread(target=self.server.serve_forever, kwargs=run, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


class RealFilesTests(AgentTestCase):
    async def test_the_files_of_a_real_agent_make_a_whole_tree(self):
        (self.cwd / "calc.py").write_text("def add(a, b):\n    return a * b\n", "utf-8")
        folder = self.root / "runs" / "r1" / "calc-1"
        folder.mkdir(parents=True)
        meta = {
            "run": "r1", "trial_id": "r1/calc-1", "task": "calc", "number": 1, "dataset": None,
            "project": "codingagent", "harness": "v1", "model": "m", "held_back": False,
            "started": "2026-12-28T10:00:00.000Z",
        }  # fmt: skip
        (folder / "meta.json").write_text(json.dumps(meta), "utf-8")
        with Provider() as provider:
            await asyncio.to_thread(self.work, provider.url, folder)
        for trace in (self.data / "traces").glob("*.jsonl"):
            (folder / "traces").mkdir(exist_ok=True)
            trace.replace(folder / "traces" / trace.name)
        (folder / "outcome.json").write_text('{"outcome": "judged", "solved": true}', "utf-8")

        view = TrialView(folder, meta, Clock())
        spans = view.read()
        names = {span.id: span.name for span in spans}
        tree = [(names.get(span.parent), span.name) for span in sorted(spans, key=lambda s: s.start)]
        sub, investigator = "agent of subagent_codebase_investigator", "subagent_codebase_investigator"
        expected = {
            (None, "agent"): 1,
            ("agent", "model call"): 4,
            ("agent", "read_file"): 1,
            ("agent", "list_dir"): 1,
            ("agent", investigator): 1,
            (investigator, sub): 1,
            (sub, "model call"): 2,
            (sub, "grep"): 1,
            ("agent", "edit"): 1,
            ("agent", "final check"): 1,
            ("final check", "model call"): 2,
            ("final check", "shell"): 1,
        }
        self.assertEqual({pair: tree.count(pair) for pair in tree}, expected)
        tools = [span for span in spans if span.type == "tool"]
        self.assertEqual({span.metadata["time"] for span in tools}, {"exact"})
        problems = "lines_that_cannot_be_read messages_not_recorded tool_calls_with_estimated_time"
        root = next(span for span in spans if span.parent is None)
        self.assertFalse(set(problems.split()) & set(root.metadata))
        check = next(span for span in spans if span.name == "final check")
        self.assertEqual(check.metadata["cases"], {"2 and 3 give 5": True})

    def work(self, url: str, folder: Path) -> None:
        async def run():
            model = ModelConfig(name="m", base_url=address, api_key="any")
            settings = self.config(final_check=True, approval=ApprovalPolicy.AUTO, model=model)
            async with Agent(settings, lambda _: True) as agent:
                async for _ in agent.run("Repair add, it must add"):
                    pass

        with Gateway(url, "upstream-key", "m", per_minute=1000) as gateway:
            token = gateway.open_trial("r1/calc-1", folder / "gateway.jsonl")
            address = f"http://127.0.0.1:{gateway.port}/{token}/v1"
            asyncio.run(run())
            gateway.close_trial(token)
