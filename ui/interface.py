from pathlib import Path
import asyncio
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Header, Footer, RichLog, Input
from rich.markup import escape
from rich.text import Text
from core.commands import process_command
from core.server_manager import MCPServerManager
from core.llm_agent import AIToolAgent
from ui.output_renderer import OutputRenderer
from ui.input_handler import HistoryInput
from ui.server_sidebar import ServerToolsSidebar
from ui.status_bar import StatusBar
from ui.search_box import SearchBox
from features.chat_logger import ChatLogger
from features.macros import MacroManager
from features.notifications import NotificationManager
from features.scripting import ScriptManager

THEMES_DIR = (Path(__file__).parent / "../assets/themes").resolve()
CSS_PATH = THEMES_DIR / "default.css"


def _resolve_theme_css(config) -> Path:
    """Resolves the configured theme stylesheet, falling back to default.css."""
    ui_cfg = getattr(config, "ui", None) or (config.get("ui", {}) if isinstance(config, dict) else {})
    theme_name = getattr(ui_cfg, "theme", "default") if hasattr(ui_cfg, "theme") else ui_cfg.get("theme", "default")
    safe_name = Path(str(theme_name or "default")).name
    if not safe_name.endswith(".css"):
        safe_name = f"{safe_name}.css"
    candidate = (THEMES_DIR / safe_name).resolve()
    if candidate.is_file():
        return candidate
    return CSS_PATH

class MCPApp(App):
    """A Textual-based MCP client."""

    BINDINGS = [
        Binding("f2", "toggle_sidebar", "Toggle MCP Sidebar", show=True),
        Binding("ctrl+b", "toggle_sidebar", "Toggle MCP Sidebar", show=False),
        Binding("f3", "toggle_status_bar", "Toggle Status Bar", show=True),
        Binding("ctrl+f", "toggle_search", "Search Scrollback", show=True),
        Binding("f4", "toggle_search", "Search Scrollback", show=False),
    ]

    def __init__(self, config, **kwargs):
        super().__init__(css_path=_resolve_theme_css(config), **kwargs)
        self.config = config
        logging_cfg = getattr(config, "logging", None) or (config.get("logging", {}) if isinstance(config, dict) else {})
        enabled = getattr(logging_cfg, "enabled", True) if hasattr(logging_cfg, "enabled") else logging_cfg.get("enabled", True)
        log_dir = getattr(logging_cfg, "path", "logs") if hasattr(logging_cfg, "path") else logging_cfg.get("path", "logs")
        level = getattr(logging_cfg, "level", "full") if hasattr(logging_cfg, "level") else logging_cfg.get("level", "full")
        self.logger = ChatLogger(enabled=enabled, log_dir=log_dir, level=level)

        initial_macros = getattr(config, "macros", None) or (config.get("macros", {}) if isinstance(config, dict) else {})
        self.macros = MacroManager(initial_macros if isinstance(initial_macros, dict) else {})

        self.notifications = NotificationManager(app=self)
        self.scripts = ScriptManager(app=self)
        self.server_manager = MCPServerManager(
            roots=getattr(config, "roots", None),
            on_progress=self._on_mcp_progress,
            on_log=self._on_mcp_log,
        )
        mcp_servers = getattr(config, "mcp_servers", {})
        if isinstance(mcp_servers, dict):
            for s_name, s_def in mcp_servers.items():
                self.server_manager.register_server(
                    name=s_name,
                    command=s_def.command,
                    args=s_def.args,
                    env=s_def.env,
                    transport=getattr(s_def, "transport", "stdio"),
                    url=getattr(s_def, "url", "") or None,
                    headers=getattr(s_def, "headers", None),
                )

        self.renderer = OutputRenderer(self)

        llm_cfg = getattr(config, "llm", None)
        if not llm_cfg:
            from config.loader import LLMConfig
            llm_cfg = LLMConfig()
        self.llm_agent = AIToolAgent(config=llm_cfg, server_manager=self.server_manager)
        if getattr(llm_cfg, "sampling_enabled", False):
            from core.sampling import SamplingController
            self.sampling = SamplingController(
                self.llm_agent,
                max_tokens=getattr(llm_cfg, "sampling_max_tokens", 1024),
                rate_limit_per_min=getattr(llm_cfg, "sampling_rate_limit_per_min", 10),
            )
            self.server_manager.on_sampling = self.sampling.handle_create_message
            for sess in self.server_manager.servers.values():
                sess.on_sampling = self.sampling.handle_create_message
        self._shutdown_done: bool = False
        self._pending_approval: asyncio.Future[bool] | None = None

    def compose(self) -> ComposeResult:
        """Create child widgets for the app."""
        yield Header()
        with Horizontal(id="content_area"):
            yield RichLog(id="chat_window", wrap=True)
            yield ServerToolsSidebar(id="server_sidebar")
        yield SearchBox(id="search_box")
        yield StatusBar(id="status_bar")
        yield HistoryInput(placeholder="Enter command or message...", id="input_bar")
        yield Footer()

    def _on_mcp_progress(self, server_name: str, params: dict) -> None:
        """Displays streaming progress notifications from MCP servers."""
        if not hasattr(self, "renderer"):
            return
        prog = params.get("progress")
        total = params.get("total")
        msg = params.get("message", "")
        ratio = f"{prog}/{total}" if total is not None else f"{prog}"
        suffix = f" — {escape(str(msg))}" if msg else ""
        self.renderer.write(f"[dim cyan]⏳ [{escape(server_name)}] progress {ratio}{suffix}[/]")

    def _on_mcp_log(self, server_name: str, params: dict) -> None:
        """Displays structured server log notifications (notifications/message)."""
        if not hasattr(self, "renderer"):
            return
        level = str(params.get("level", "info")).upper()
        data = escape(str(params.get("data", "")))
        self.renderer.write(f"[dim][{escape(server_name)}:{escape(level)}] {data}[/]")

    def _update_subtitle(self) -> None:
        """Updates the header subtitle with live MCP and LLM telemetry."""
        mgr = getattr(self, "server_manager", None)
        if mgr:
            servers = mgr.list_servers()
            total = len(servers)
            connected = sum(1 for s in servers if s.get("status") == "connected")
            tool_cnt = len(mgr.get_all_tools())
            mcp_label = f"MCP: {connected}/{total} ({tool_cnt} tools)"
        else:
            mcp_label = "MCP: 0/0"

        agent = getattr(self, "llm_agent", None)
        if agent and getattr(agent.config, "enabled", False):
            llm_label = f"{agent.config.provider}/{agent.config.model}"
        else:
            llm_label = "OFF"

        self.sub_title = f"{mcp_label} | LLM: {llm_label}"

    def on_mount(self) -> None:
        """Called when the app is mounted."""
        self.title = "MCP-Client"
        self._update_subtitle()

        # Check configured initial visibility for the MCP Explorer sidebar and status bar
        ui_cfg = getattr(self.config, "ui", None) or (self.config.get("ui", {}) if isinstance(self.config, dict) else {})
        if hasattr(ui_cfg, "show_sidebar"):
            show_sidebar = ui_cfg.show_sidebar
        elif isinstance(ui_cfg, dict):
            show_sidebar = ui_cfg.get("show_sidebar", ui_cfg.get("show_user_list", True))
        else:
            show_sidebar = True
        if not show_sidebar:
            try:
                self.query_one(ServerToolsSidebar).add_class("hidden")
            except Exception:
                pass

        show_status_bar = getattr(ui_cfg, "show_status_bar", True) if hasattr(ui_cfg, "show_status_bar") else ui_cfg.get("show_status_bar", True)
        if not show_status_bar:
            try:
                self.query_one(StatusBar).add_class("hidden")
            except Exception:
                pass

        self.set_interval(1.0, self._tick_status_bar)

        # Load the ASCII art logo from the file
        logo_path = (Path(__file__).parent / "../assets/logo.txt").resolve()
        try:
            with open(logo_path, "r") as f:
                logo_text = f.read()
        except FileNotFoundError:
            logo_text = ""

        if logo_text.strip():
            self.renderer.write(logo_text)

        self.renderer.write_success("Welcome to the MCP Client!")
        self.renderer.write("Type [bold cyan]/help[/] for a list of commands, or [bold cyan]/tools[/] for available MCP tools.")
        self.query_one("#input_bar").focus()

        # Auto-connect configured MCP servers
        if hasattr(self, "server_manager") and self.server_manager.servers:
            for s_name in self.server_manager.servers:
                asyncio.create_task(self._auto_start_mcp_server(s_name))

    async def _auto_start_mcp_server(self, name: str) -> None:
        """Asynchronously starts a configured MCP server in the background on startup."""
        try:
            ok = await self.server_manager.start_server(name)
            if ok:
                session = self.server_manager.get_server(name)
                tools_cnt = len(session.tools) if session else 0
                self.renderer.write_success(f"MCP server '[bold cyan]{name}[/]' connected ({tools_cnt} tools available).")
            else:
                session = self.server_manager.get_server(name)
                err = session.last_error if session else "Unknown error"
                self.renderer.write_warning(f"Could not connect MCP server '{name}': {err}")
        except Exception as e:
            self.renderer.write_error(f"Error starting MCP server '{name}': {e}")
        finally:
            self._update_subtitle()
            try:
                self.query_one(ServerToolsSidebar).refresh_servers()
            except Exception:
                pass

    def action_toggle_sidebar(self) -> None:
        """Toggles the visibility of the MCP server & tools sidebar."""
        try:
            sidebar = self.query_one(ServerToolsSidebar)
            visible = sidebar.toggle()
            if hasattr(self, "renderer"):
                state = "shown" if visible else "hidden"
                self.renderer.write_info(f"MCP Explorer sidebar {state}.")
        except Exception:
            pass

    def _tick_status_bar(self) -> None:
        """Periodic tick to update the status bar clock and MCP telemetry."""
        self._update_subtitle()
        try:
            self.query_one(StatusBar).refresh_status()
        except Exception:
            pass
        try:
            self.query_one(ServerToolsSidebar).refresh_servers()
        except Exception:
            pass

    def action_toggle_status_bar(self) -> None:
        """Toggles the visibility of the bottom status bar."""
        try:
            bar = self.query_one(StatusBar)
            visible = bar.toggle()
            if hasattr(self, "renderer"):
                state = "shown" if visible else "hidden"
                self.renderer.write_info(f"Status bar {state}.")
        except Exception:
            pass

    def action_toggle_search(self) -> None:
        """Toggles the interactive search box."""
        try:
            self.query_one(SearchBox).toggle()
        except Exception:
            pass

    async def request_tool_approval(self, tool_name: str, args: dict) -> bool:
        """Prompts the user for HITL confirmation before running a protected/destructive tool."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_approval = fut
        self.renderer.write_warning(
            f"Approval required to run tool '{escape(tool_name)}' with args: {escape(str(args))}. "
            "Type /approve to allow or /deny to block."
        )
        try:
            return await fut
        finally:
            if self._pending_approval is fut:
                self._pending_approval = None

    def resolve_tool_approval(self, approved: bool) -> bool:
        """Resolves a pending HITL approval prompt, returning True if one was active."""
        fut = self._pending_approval
        if fut and not fut.done():
            fut.set_result(approved)
            return True
        return False

    def cancel_active_commands(self) -> int:
        """Cancels any currently running command/LLM workers and returns the count cancelled."""
        cancelled = 0
        for worker in list(self.workers):
            if worker.group == "commands" and worker.is_running:
                worker.cancel()
                cancelled += 1
        return cancelled

    @work(group="commands", exclusive=False, exit_on_error=False)
    async def _run_user_command(self, user_input: str) -> None:
        """Executes a user command or AI prompt in a background Textual worker."""
        try:
            await process_command(self, user_input)
        except asyncio.CancelledError:
            if hasattr(self, "renderer"):
                self.renderer.write_warning("Active command cancelled.")
        except Exception as e:
            if hasattr(self, "renderer"):
                self.renderer.write_error(f"Command failed: {escape(str(e))}")

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        """Called when the user presses Enter in the input bar."""
        if event.input.id != "input_bar":
            return

        user_input = event.value
        event.input.value = ""

        if hasattr(event.input, "add_history"):
            event.input.add_history(user_input)

        stripped = user_input.strip()
        if not stripped:
            return

        lower = stripped.lower()
        if lower == "/approve":
            if self.resolve_tool_approval(True):
                self.renderer.write_success("Tool execution approved.")
            else:
                self.renderer.write_info("No pending tool approval request.")
            return
        if lower == "/deny":
            if self.resolve_tool_approval(False):
                self.renderer.write_warning("Tool execution denied.")
            else:
                self.renderer.write_info("No pending tool approval request.")
            return
        if lower == "/cancel":
            self.resolve_tool_approval(False)
            count = self.cancel_active_commands()
            if count:
                self.renderer.write_warning(f"Cancelling {count} active command(s)...")
            else:
                self.renderer.write_info("No active commands to cancel.")
            return

        # Dispatch asynchronously so the TUI remains responsive
        self._run_user_command(user_input)

    async def on_unmount(self) -> None:
        """Called when the app is unmounted; cleanly shuts down background resources."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        if hasattr(self, "server_manager"):
            await self.server_manager.stop_all()
        if hasattr(self, "llm_agent") and hasattr(self.llm_agent, "close"):
            await self.llm_agent.close()
        if hasattr(self, "scripts"):
            self.scripts.stop_all()
