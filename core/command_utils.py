"""Shared output, streaming, and AI dispatch helpers for command handlers."""

from __future__ import annotations
from typing import Callable
from rich.markup import escape
from textual.app import App


def emit(app: App, msg: str, style: str = "info") -> None:
    """Writes a styled message through the app renderer, falling back to #chat_window."""
    renderer = getattr(app, "renderer", None)
    if renderer:
        if style == "success":
            renderer.write_success(msg)
        elif style == "warning":
            renderer.write_warning(msg)
        elif style == "error":
            renderer.write_error(msg)
        else:
            renderer.write(msg)
    else:
        app.query_one("#chat_window").write(msg)


def refresh_sidebar(app: App) -> None:
    """Refreshes the MCP Explorer sidebar if mounted."""
    try:
        from ui.server_sidebar import ServerToolsSidebar
        app.query_one(ServerToolsSidebar).refresh_servers()
    except Exception:
        pass


class LineStreamWriter:
    """Line-buffered writer that streams AI response chunks safely into the TUI."""

    def __init__(self, emit_fn: Callable[[str], None]):
        self._emit_fn = emit_fn
        self._buffer = ""
        self._started = False
        self.emitted_any = False

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._flush_line(line)

    def _flush_line(self, line: str) -> None:
        self.emitted_any = True
        if not self._started:
            self._started = True
            self._emit_fn(f"[bold magenta]AI Assistant:[/] {escape(line)}")
        else:
            self._emit_fn(f"  {escape(line)}")

    def close(self) -> None:
        if self._buffer:
            self._flush_line(self._buffer)
            self._buffer = ""


async def run_ai_prompt(app: App, prompt: str) -> None:
    """Runs a prompt through the configured LLM agent with streaming or Markdown output."""
    renderer = getattr(app, "renderer", None)
    agent = getattr(app, "llm_agent", None)
    if not agent or not getattr(agent.config, "enabled", False):
        emit(app, "LLM agent is disabled. Enable it with /llm toggle or in config/settings.yaml.", "warning")
        return

    emit(app, f"[bold cyan]You:[/] {escape(prompt)}")

    def on_status(status_msg: str) -> None:
        emit(app, f"[dim yellow]⚡ {escape(status_msg)}[/]")

    stream = LineStreamWriter(lambda line: emit(app, line))
    try:
        provider = (getattr(agent.config, "provider", "mock") or "mock").lower()
        use_streaming = provider != "mock"
        reply = await agent.process_user_message(
            prompt,
            on_status=on_status,
            on_chunk=stream.feed if use_streaming else None,
            on_approve=getattr(app, "request_tool_approval", None),
        )
        stream.close()
        if not stream.emitted_any:
            if renderer and hasattr(renderer, "write_markdown"):
                renderer.write("[bold magenta]AI Assistant:[/]", category="chat")
                renderer.write_markdown(reply, category="chat")
            else:
                emit(app, f"[bold magenta]AI Assistant:[/] {escape(reply)}")
                if renderer and hasattr(renderer, "run_incoming_hooks"):
                    renderer.run_incoming_hooks(reply)
        elif renderer and hasattr(renderer, "run_incoming_hooks"):
            renderer.run_incoming_hooks(reply)
    except Exception as e:
        stream.close()
        emit(app, f"AI Assistant error: {escape(str(e))}", "error")
