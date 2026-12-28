"""Command registry and dispatcher for the MCP terminal client."""

from __future__ import annotations
from rich.markup import escape
from textual.app import App

from core.command_utils import emit, run_ai_prompt
from core.commands_llm import command_ai, command_llm
from core.commands_mcp import (
    command_call,
    command_prompts,
    command_read,
    command_resources,
    command_roots,
    command_servers,
    command_sidebar,
    command_tools,
)
from core.commands_utility import (
    command_approve,
    command_cancel,
    command_clear,
    command_deny,
    command_help,
    command_log,
    command_macro,
    command_notify,
    command_quit,
    command_search,
    command_status,
    command_ticker,
    command_trigger,
)

COMMAND_REGISTRY = {
    "quit": command_quit,
    "cancel": command_cancel,
    "approve": command_approve,
    "deny": command_deny,
    "help": command_help,
    "log": command_log,
    "macro": command_macro,
    "notify": command_notify,
    "trigger": command_trigger,
    "ticker": command_ticker,
    "status": command_status,
    "search": command_search,
    "find": command_search,
    "clear": command_clear,
    "servers": command_servers,
    "tools": command_tools,
    "call": command_call,
    "resources": command_resources,
    "read": command_read,
    "prompts": command_prompts,
    "roots": command_roots,
    "sidebar": command_sidebar,
    "explorer": command_sidebar,
    "ai": command_ai,
    "ask": command_ai,
    "llm": command_llm,
}


async def process_command(app: App, user_input: str, depth: int = 0):
    """Processes user input, distinguishing between local commands, macros, and AI prompts."""
    if depth > 10:
        emit(app, "Macro recursion limit exceeded.", "error")
        return

    stripped = user_input.strip()
    if not stripped:
        return

    if not stripped.startswith("/"):
        agent = getattr(app, "llm_agent", None)
        if agent and getattr(agent.config, "enabled", False):
            await run_ai_prompt(app, stripped)
            return
        emit(app, "No active LLM agent or connection.", "warning")
        emit(app, "Type [cyan]/help[/] for commands or [cyan]/call <tool>[/] to run MCP tools.")
        return

    parts = stripped[1:].split()
    if not parts:
        emit(app, "No command specified. Type [bold cyan]/help[/] for available commands.", "warning")
        return

    command_name = parts[0].lower()
    args = parts[1:]

    command_func = COMMAND_REGISTRY.get(command_name)
    if command_func:
        await command_func(app, args)
        return

    macro_mgr = getattr(app, "macros", None)
    if macro_mgr and macro_mgr.get_macro(command_name):
        for cmd in macro_mgr.expand(command_name, args):
            await process_command(app, cmd, depth=depth + 1)
        return

    emit(app, f"Unknown command: [white]/{escape(command_name)}[/]. Type /help for a list of commands.", "error")
