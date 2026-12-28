"""Headless Textual UI and command integration tests."""

import asyncio
import os

from textual.widgets import Tree

from config.loader import load_config
from core.commands import COMMAND_REGISTRY, process_command
from ui.input_handler import HistoryInput
from ui.interface import CSS_PATH, MCPApp, _resolve_theme_css
from ui.server_sidebar import ServerToolsSidebar
from ui.status_bar import StatusBar


def test_theme_resolution_fallback():
    cfg = load_config()
    assert _resolve_theme_css(cfg) == CSS_PATH
    cfg.ui.theme = "nonexistent"
    assert _resolve_theme_css(cfg) == CSS_PATH
    cfg.ui.theme = "../../etc/passwd"
    assert _resolve_theme_css(cfg) == CSS_PATH


def test_tui_commands_sidebar_markup_markdown_and_quit():
    async def run():
        cfg = load_config()
        app = MCPApp(config=cfg)
        pid = None
        async with app.run_test() as pilot:
            session = app.server_manager.get_server("sample")
            for _ in range(50):
                if session and session.status == "connected":
                    break
                await pilot.pause(0.05)
            assert session and session.status == "connected"
            pid = session.process.pid

            # Telemetry & layout
            assert "MCP: 1/1" in app.sub_title
            assert app.query_one(StatusBar).styles.dock in (None, "none")

            # Autocomplete matches COMMAND_REGISTRY
            inp = app.query_one("#input_bar", HistoryInput)
            assert set(COMMAND_REGISTRY.keys()).issubset(set(inp._get_available_commands()))

            # Interactive Tree sidebar prefill
            sidebar = app.query_one(ServerToolsSidebar)
            sidebar.refresh_servers()
            await pilot.pause(0.05)
            tree = app.query_one("#server_sidebar_tree", Tree)
            leaves = []

            def walk(node):
                if not node.children:
                    leaves.append(node)
                for c in node.children:
                    walk(c)

            walk(tree.root)
            tool_node = next(n for n in leaves if isinstance(n.data, dict) and n.data.get("name") == "echo")
            sidebar.on_tree_node_selected(Tree.NodeSelected(tool_node))
            assert inp.value == "/call echo {}"

            # Markup escaping, fallback, and Markdown rendering
            app.renderer.write("[/invalid] [unclosed")
            app.renderer.write_markdown("# Title\n\n- bullet")
            await process_command(app, "echo [/bold] [link](https://example.com)")

            # Core slash commands
            for cmd in ("/help", "/status", "/tools", "/resources", "/read memo://welcome", "/prompts", "/prompts system_check", "/llm status", "/quit"):
                await process_command(app, cmd)

            history = "\n".join(e.text for e in app.renderer.line_history)
            assert "MCP Servers:" in history
            assert "memo://welcome" in history
            assert "Title" in history
            assert "[bold cyan]" not in history

        assert session.status == "stopped"
        alive = True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
        assert not alive

    asyncio.run(run())


def test_tui_non_blocking_worker_and_cancel():
    async def run():
        cfg = load_config()
        app = MCPApp(config=cfg)
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow_llm(prompt, on_status=None, on_chunk=None, on_approve=None):
            started.set()
            try:
                await asyncio.sleep(5)
                return "too slow"
            except asyncio.CancelledError:
                cancelled.set()
                raise

        app.llm_agent.process_user_message = slow_llm

        async with app.run_test() as pilot:
            inp = app.query_one("#input_bar", HistoryInput)
            inp.value = "slow prompt"
            await pilot.press("enter")
            await pilot.pause(0.05)
            assert inp.value == ""
            assert started.is_set()

            inp.value = "/help"
            await pilot.press("enter")
            await pilot.pause(0.05)
            assert any("Available Commands:" in e.text for e in app.renderer.line_history)

            inp.value = "/cancel"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert cancelled.is_set()

    asyncio.run(run())
