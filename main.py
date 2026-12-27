import asyncio
from contextlib import contextmanager
from pathlib import Path
import signal
import sys
from textwrap import shorten
import threading
from typing import Any, Coroutine, Iterator
import zipfile

import click
from rich.markup import escape

from agent.agent import Agent
from agent.events import AgentEventType
from agent.persistence import PersistenceManager, SessionSnapshot
from agent.plan import Plan, PlannedWork
from agent.session import Session
from config.config import ApprovalPolicy, Config
from config.loader import load_config
from safety.trust import trust
from tools.base import Question, ToolConfirmation
from ui.tui import TUI, get_console
from workspace.history import Plan as UndoPlan

console = get_console()

FILES_BACK_NOTE = (
    "[Harness] The user took back changes of files. What you know of the files may be "
    "outdated: read them again before you rely on them."
)


class CLI:
    def __init__(self, config: Config):
        self.agent: Agent | None = None
        self.config = config
        self.tui = TUI(config, console)
        self._current_task: asyncio.Task | None = None
        self._waiting_for_user = False

    async def run_single(self, message: str) -> str | None:
        # In a script or a pipe nobody can answer, so risky actions are refused.
        can_ask = sys.stdin.isatty()

        async with Agent(
            self.config,
            confirmation_callback=self._ask_for_approval if can_ask else None,
            question_callback=self._ask_question if can_ask else None,
        ) as agent:
            self.agent = agent
            with self._handle_ctrl_c():
                return await self._run_interruptible(self._process_message(message))

    async def run_interactive(self) -> str | None:
        objective = self.config.project_objective
        self.tui.print_welcome(
            self.config.project_name,
            lines=[
                *([objective, ""] if objective else []),
                f"model: {self.config.model_name}",
                f"cwd: {self.config.cwd}",
                "commands: /help /config /approval /model /exit",
            ],
        )

        async with Agent(
            self.config,
            confirmation_callback=self._ask_for_approval,
            question_callback=self._ask_question,
        ) as agent:
            self.agent = agent
            with self._handle_ctrl_c():
                while True:
                    try:
                        user_input = console.input(self._get_prompt()).strip()
                        if not user_input:
                            continue

                        if user_input.startswith("/"):
                            should_continue = await self._run_interruptible(
                                self._handle_command(user_input)
                            )
                            if should_continue is False:
                                break
                            continue

                        await self._run_interruptible(self._process_message(user_input))
                    except KeyboardInterrupt:
                        console.print("\n[dim]Use /exit to quit[/dim]")
                    except EOFError:
                        break

        console.print("\n[dim]Goodbye![/dim]")

    def _get_prompt(self) -> str:
        mode = "[warning]plan[/warning] " if self.config.plan_mode else ""
        return f"\n{mode}[user]>[/user] "

    @contextmanager
    def _handle_ctrl_c(self) -> Iterator[None]:
        """Make Ctrl+C stop the current request instead of the whole program."""
        if threading.current_thread() is not threading.main_thread():
            yield  # only the main thread may do this
            return
        loop = asyncio.get_running_loop()

        def on_interrupt(signum: int, frame: Any) -> None:
            task = self._current_task
            if task and not task.done() and not self._waiting_for_user:
                loop.call_soon_threadsafe(task.cancel)
            else:
                raise KeyboardInterrupt

        previous_handler = signal.signal(signal.SIGINT, on_interrupt)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous_handler)

    async def _run_interruptible(self, work: Coroutine[Any, Any, Any]) -> Any:
        self._current_task = asyncio.create_task(work)
        try:
            return await self._current_task
        except asyncio.CancelledError:
            self.tui.end_assistant()
            console.print("\n[warning]Interrupted[/warning]")
            return None
        finally:
            self._current_task = None

    def _ask_for_approval(self, confirmation: ToolConfirmation) -> bool:
        try:
            with self._wait_for_user():
                return self.tui.handle_confirmation(confirmation)
        except (KeyboardInterrupt, EOFError):
            console.print("\n[warning]Not approved[/warning]")
            return False

    def _ask_question(self, question: Question) -> str | None:
        try:
            with self._wait_for_user():
                return self.tui.ask_question(question)
        except EOFError:
            return None
        except KeyboardInterrupt:
            # Unlike a refusal, no answer to a question says what to do instead.
            if self._current_task:
                self._current_task.cancel()
            return None

    @contextmanager
    def _wait_for_user(self) -> Iterator[None]:
        """Ctrl+C now belongs to the question and not to the request."""
        self._waiting_for_user = True
        try:
            yield
        finally:
            self._waiting_for_user = False

    def _get_tool_kind(self, tool_name: str) -> str | None:
        # The model can ask for a tool that does not exist.
        tool = self.agent.session.tool_registry.get(tool_name)
        return tool.kind.value if tool else None

    def _create_snapshot(self) -> SessionSnapshot:
        session = self.agent.session
        return SessionSnapshot(
            session_id=session.session_id,
            created_at=session.created_at,
            updated_at=session.updated_at,
            turn_count=session.turn_count,
            log=session.conversation.to_list(),
            total_usage=session.conversation.total_usage,
            plan=session.plan.model_dump() if session.plan else None,
        )

    async def _load_snapshot(self, snapshot: SessionSnapshot) -> Session:
        """Replace the current conversation with a saved one."""
        session = Session(config=self.config)
        session.approval_manager.confirmation_callback = self._ask_for_approval
        session.approval_manager.question_callback = self._ask_question
        await session.initialize()
        session.session_id = snapshot.session_id
        session.created_at = snapshot.created_at
        session.updated_at = snapshot.updated_at
        session.turn_count = snapshot.turn_count

        session.conversation.load(snapshot.log)
        session.conversation.total_usage = snapshot.total_usage
        if snapshot.plan:
            session.work = PlannedWork(Plan(**snapshot.plan))

        previous_session = self.agent.session
        self.agent.session = session
        previous = previous_session.tool_registry.workspace
        session.tool_registry.workspace.take_history(previous)
        await previous.close()
        await previous_session.client.close()
        await previous_session.mcp_manager.shutdown()

        return session

    async def _save_files(self, file: Path) -> None:
        workspace = self.agent.session.tool_registry.workspace
        try:
            await asyncio.to_thread(workspace.save_files, file)
        except OSError as e:
            console.print(f"[error]Only the conversation was saved: {escape(str(e))}[/error]")

    async def _restore_files(self, file: Path) -> None:
        if not file.exists():
            console.print("This checkpoint holds only the conversation.")
            return
        workspace = self.agent.session.tool_registry.workspace
        try:
            plan = await asyncio.to_thread(workspace.plan_restore, file)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
            console.print(f"[error]The files stay as they are: {escape(str(e))}[/error]")
            return
        if plan is None:
            console.print("The files are the same as in the checkpoint.")
            return
        await self._put_back(plan, "Bring the files back too?")

    async def _plan(self, request: str) -> None:
        session = self.agent.session
        if request.lower() == "go":
            if session.last_plan is None:
                console.print("There is no plan yet. Ask for one: /plan <request>")
                return
            session.start_work(session.last_plan)
            await self._process_message("I approve the last plan. Carry it out.")
            return
        session.switch_plan_mode(True)
        console.print(
            "Plan mode is on: nothing is changed until you approve a plan. /act switches it off."
        )
        if request:
            await self._process_message(request)

    async def _undo(self) -> None:
        workspace = self.agent.session.tool_registry.workspace
        plan = await asyncio.to_thread(workspace.plan_undo)
        if plan is None:
            console.print("Nothing to undo: no request of this session changed files.")
            return
        console.print(f"Changed by: {escape(shorten(plan.request, 100))}")
        await self._put_back(plan, "Take this back?")

    async def _put_back(self, plan: UndoPlan, question: str) -> None:
        workspace = self.agent.session.tool_registry.workspace
        self._show_plan(plan)
        if not plan.files or not self._confirm(question):
            console.print("The files were not changed.")
            return
        failed = await asyncio.to_thread(workspace.put_back, plan)
        for problem in failed:
            console.print(f"[error]Not brought back: {escape(problem)}[/error]")
        done = len(plan.files) - len(failed)
        console.print(f"[success]{done} files brought back[/success]")
        if done:
            self.agent.session.conversation.add_note(FILES_BACK_NOTE)

    def _show_plan(self, plan: UndoPlan) -> None:
        for path, state in plan.files.items():
            what = "delete " if state.digest is None else "restore"
            mark = ""
            if path in plan.changed_since:
                mark = " [warning](changed since, not by the agent: that is lost)[/warning]"
            console.print(f"  {what} {escape(self._show_path(path))}{mark}")
        for path in plan.lost:
            console.print(
                f"  [warning]no copy, stays as it is: {escape(self._show_path(path))}[/warning]"
            )
        if plan.unwatched:
            console.print("  [warning]Too many files to see what commands changed[/warning]")

    def _show_path(self, path: Path) -> str:
        root = self.agent.session.tool_registry.workspace.root
        return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)

    def _confirm(self, question: str) -> bool:
        try:
            with self._wait_for_user():
                answer = console.input(f"{question} [y/N] ")
        except (KeyboardInterrupt, EOFError):
            return False
        return answer.strip().lower() in {"y", "yes"}

    async def _process_message(self, message: str) -> str | None:
        if not self.agent:
            return None

        assistant_streaming = False
        final_response: str | None = None

        async for event in self.agent.run(message):
            if event.type == AgentEventType.TEXT_DELTA:
                content = event.data.get("content", "")
                if not assistant_streaming:
                    self.tui.begin_assistant()
                    assistant_streaming = True
                self.tui.stream_assistant_delta(content)
            elif event.type == AgentEventType.TEXT_COMPLETE:
                if assistant_streaming:
                    self.tui.end_assistant()
                    assistant_streaming = False
            elif event.type == AgentEventType.NOTICE:
                console.print(f"\n[dim]{escape(event.data['text'])}[/dim]")
            elif event.type == AgentEventType.AGENT_END:
                # None unless the run was completed, whatever it said before.
                final_response = event.data.get("response")
                outcome = event.data.get("outcome")
                if outcome.checks:
                    console.print(f"\n[dim]{escape(outcome.checks)}[/dim]")
            elif event.type == AgentEventType.AGENT_ERROR:
                error = event.data.get("error", "Unknown error")
                if assistant_streaming:
                    self.tui.end_assistant()
                    assistant_streaming = False
                console.print(f"\n[error]Error: {escape(str(error))}[/error]")
            elif event.type == AgentEventType.TOOL_CALL_START:
                tool_name = event.data.get("name", "unknown")
                tool_kind = self._get_tool_kind(tool_name)
                self.tui.tool_call_start(
                    event.data.get("call_id", ""),
                    tool_name,
                    tool_kind,
                    event.data.get("arguments", {}),
                )
            elif event.type == AgentEventType.TOOL_CALL_COMPLETE:
                tool_name = event.data.get("name", "unknown")
                tool_kind = self._get_tool_kind(tool_name)
                self.tui.tool_call_complete(
                    event.data.get("call_id", ""),
                    tool_name,
                    tool_kind,
                    event.data.get("success", False),
                    event.data.get("output", ""),
                    event.data.get("error"),
                    event.data.get("metadata"),
                    event.data.get("diff"),
                    event.data.get("truncated", False),
                    event.data.get("exit_code"),
                )

        self._show_running()
        return final_response

    def _show_running(self) -> None:
        for command in self.agent.session.tool_registry.workspace.background.running:
            shown = escape(shorten(command.command, 80))
            console.print(f"[dim]Still running: {command.id} {shown} (/stop ends it)[/dim]")

    async def _stop(self) -> None:
        workspace = self.agent.session.tool_registry.workspace
        if not workspace.background.running:
            console.print("Nothing is running in the background.")
        for command in workspace.background.running:
            await workspace.stop(command.id)
            console.print(f"Stopped {command.id}")

    async def _handle_command(self, command: str) -> bool:
        # Only the command itself ignores case: model names, for example, do not.
        parts = command.strip().split(maxsplit=1)
        cmd_name = parts[0].lower()
        cmd_args = parts[1].strip() if len(parts) > 1 else ""
        if cmd_name == "/exit" or cmd_name == "/quit":
            return False
        elif cmd_name == "/help":
            self.tui.show_help()
        elif cmd_name == "/clear":
            await self.agent.session.clear()
            console.print("[success]Conversation cleared [/success]")
        elif cmd_name == "/config":
            console.print("\n[bold]Current Configuration[/bold]")
            console.print(f"  Model: {self.config.model_name}")
            console.print(f"  Temperature: {self.config.temperature}")
            console.print(f"  Approval: {self.config.approval.value}")
            console.print(f"  Working Dir: {self.config.cwd}")
            console.print(f"  Max Turns: {self.config.max_turns}")
            console.print(f"  Hooks Enabled: {self.config.hooks_enabled}")
        elif cmd_name == "/model":
            if cmd_args:
                self.config.model_name = cmd_args
                console.print(f"[success]Model changed to: {cmd_args} [/success]")
            else:
                console.print(f"Current model: {self.config.model_name}")
        elif cmd_name == "/approval":
            if cmd_args:
                try:
                    approval = ApprovalPolicy(cmd_args.lower())
                    self.config.approval = approval
                    self.agent.session.approval_manager.policy = approval
                    console.print(
                        f"[success]Approval policy changed to: {approval.value} [/success]"
                    )
                except ValueError:
                    console.print(
                        f"[error]Incorrect approval policy: {escape(cmd_args)} [/error]"
                    )
                    console.print(
                        f"Valid options: {', '.join(p.value for p in ApprovalPolicy)}"
                    )
            else:
                console.print(f"Current approval policy: {self.config.approval.value}")
        elif cmd_name == "/stats":
            stats = self.agent.session.get_stats()
            console.print("\n[bold]Session Statistics [/bold]")
            for key, value in stats.items():
                console.print(f"   {key}: {value}")
        elif cmd_name == "/tools":
            tools = self.agent.session.tool_registry.get_tools()
            console.print(f"\n[bold]Available tools ({len(tools)}) [/bold]")
            for tool in tools:
                console.print(f"  • {tool.name}")
        elif cmd_name == "/mcp":
            mcp_servers = self.agent.session.mcp_manager.get_all_servers()
            console.print(f"\n[bold]MCP Servers ({len(mcp_servers)}) [/bold]")
            for server in mcp_servers:
                status = server["status"]
                status_color = "green" if status == "connected" else "red"
                console.print(
                    f"  • {server['name']}: [{status_color}]{status}[/{status_color}] ({server['tools']} tools)"
                )
        elif cmd_name == "/save":
            PersistenceManager(self.config).save_session(self._create_snapshot())
            console.print(
                f"[success]Session saved: {self.agent.session.session_id}[/success]"
            )
        elif cmd_name == "/sessions":
            sessions = PersistenceManager(self.config).list_sessions()
            console.print("\n[bold]Saved Sessions[/bold]")
            for s in sessions:
                console.print(
                    f"  • {s['session_id']} (turns: {s['turn_count']}, updated: {s['updated_at']})"
                )
        elif cmd_name == "/resume":
            if not cmd_args:
                console.print("[error]Usage: /resume <session_id> [/error]")
            else:
                snapshot = PersistenceManager(self.config).load_session(cmd_args)
                if not snapshot:
                    console.print("[error]Session does not exist [/error]")
                else:
                    session = await self._load_snapshot(snapshot)
                    console.print(
                        f"[success]Resumed session: {session.session_id}[/success]"
                    )
        elif cmd_name == "/checkpoint":
            manager = PersistenceManager(self.config)
            checkpoint_id = manager.save_checkpoint(self._create_snapshot(), cmd_args)
            await self._save_files(manager.get_files_path(checkpoint_id))
            console.print(f"[success]Checkpoint created: {checkpoint_id}[/success]")
        elif cmd_name == "/checkpoints":
            checkpoints = PersistenceManager(self.config).list_checkpoints()
            console.print("\n[bold]Saved Checkpoints[/bold]")
            for c in checkpoints:
                console.print(
                    f"  • {c['checkpoint_id']} (turns: {c['turn_count']}, updated: {c['updated_at']})"
                )
        elif cmd_name == "/restore":
            if not cmd_args:
                console.print("[error]Usage: /restore <checkpoint_id> [/error]")
            else:
                snapshot = PersistenceManager(self.config).load_checkpoint(cmd_args)
                if not snapshot:
                    console.print("[error]Checkpoint does not exist [/error]")
                else:
                    session = await self._load_snapshot(snapshot)
                    console.print(
                        f"[success]Resumed session: {session.session_id}, checkpoint: {escape(cmd_args)}[/success]"
                    )
                    files = PersistenceManager(self.config).get_files_path(cmd_args)
                    await self._restore_files(files)
        elif cmd_name == "/plan":
            await self._plan(cmd_args)
        elif cmd_name == "/check":
            if cmd_args.lower() in {"on", "off"}:
                self.config.final_check = cmd_args.lower() == "on"
            state = "on" if self.config.final_check else "off"
            console.print(f"The final check is {state}. Change it with /check on or /check off")
        elif cmd_name == "/act":
            self.agent.session.switch_plan_mode(False)
            console.print("Plan mode is off. The agent may change files.")
        elif cmd_name == "/stop":
            await self._stop()
        elif cmd_name == "/undo":
            await self._undo()
        else:
            console.print(f"[error]Unknown command: {escape(cmd_name)}[/error]")

        return True


def settle_trust(folder: Path, untrusted: dict[str, Any], trust_it: bool) -> bool:
    """Ask whether what a project brings along may count. Returns the answer."""
    lines = [f"  {name}: {str(what)[:300]}" for name, what in untrusted.items()]
    if not trust_it:
        console.print(
            "\n[warning]This folder brings its own settings or code, which can run "
            "anything on your computer:[/warning]"
        )
        console.print(escape("\n".join(lines)))
        # In a script or a pipe nobody can answer.
        if sys.stdin.isatty():
            trust_it = click.confirm("Trust it? You are asked again when it changes")
    if trust_it:
        trust(folder, untrusted)
    else:
        console.print(
            "[warning]Going on without it.[/warning] Start with --trust to allow it."
        )
    return trust_it


@click.command()
@click.argument("prompt", required=False)
@click.option(
    "--cwd",
    "-c",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Current working directory",
)
@click.option("--plan", is_flag=True, help="Only look and plan, change nothing")
@click.option(
    "--trust",
    "trust_it",
    is_flag=True,
    help="Allow the tools, hooks and settings that this folder brings along",
)
def main(
    prompt: str | None,
    cwd: Path | None,
    plan: bool,
    trust_it: bool,
):
    # A redirected output may not support every symbol: replace it, do not crash.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    try:
        config = load_config(cwd=cwd)
        if config.untrusted and settle_trust(cwd or Path.cwd(), config.untrusted, trust_it):
            config = load_config(cwd=cwd)
    except Exception as e:
        console.print(f"[error]Configuration Error: {escape(str(e))}[/error]")
        sys.exit(1)

    config.plan_mode = config.plan_mode or plan
    errors = config.validate()

    if errors:
        for error in errors:
            console.print(f"[error]{escape(error)}[/error]")

        sys.exit(1)

    cli = CLI(config)

    # messages = [{"role": "user", "content": prompt}]
    if prompt:
        result = asyncio.run(cli.run_single(prompt))
        if result is None:
            sys.exit(1)
    else:
        asyncio.run(cli.run_interactive())


if __name__ == "__main__":
    main()
