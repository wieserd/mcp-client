"""General utility, logging, automation, and telemetry slash commands."""

from __future__ import annotations
from rich.markup import escape
from textual.app import App

from core.command_utils import emit


async def command_quit(app: App, args: list[str]):
    """Stops and exits the application."""
    app.exit()


async def command_cancel(app: App, args: list[str]):
    """Cancels currently running background commands or AI requests."""
    cancel_fn = getattr(app, "cancel_active_commands", None)
    if not cancel_fn:
        emit(app, "Background cancellation is not available.", "warning")
        return
    count = cancel_fn()
    if count:
        emit(app, f"Cancelling {count} active command(s)...", "warning")
    else:
        emit(app, "No active commands to cancel.", "info")


async def command_approve(app: App, args: list[str]):
    """Approves a pending human-in-the-loop tool execution request."""
    resolver = getattr(app, "resolve_tool_approval", None)
    if resolver and resolver(True):
        emit(app, "Tool execution approved.", "success")
    else:
        emit(app, "No pending tool approval request.", "info")


async def command_deny(app: App, args: list[str]):
    """Denies a pending human-in-the-loop tool execution request."""
    resolver = getattr(app, "resolve_tool_approval", None)
    if resolver and resolver(False):
        emit(app, "Tool execution denied.", "warning")
    else:
        emit(app, "No pending tool approval request.", "info")


async def command_help(app: App, args: list[str]):
    """Displays a list of available commands."""
    from core.commands import COMMAND_REGISTRY
    emit(app, "[bold cyan]Available Commands:[/]")
    for command, func in COMMAND_REGISTRY.items():
        help_text = func.__doc__ or "No description available."
        emit(app, f"  [bold green]/{command}[/]: {help_text.strip()}")


async def command_log(app: App, args: list[str]):
    """Controls session logging (Usage: /log [on|off|status])."""
    logger = getattr(app, "logger", None)
    if not logger:
        emit(app, "Logger is not initialized.", "error")
        return

    subcmd = args[0].lower() if args else "status"
    if subcmd == "on":
        logger.enable()
        emit(app, f"Chat logging enabled ({logger.get_status()}).", "success")
    elif subcmd == "off":
        logger.disable()
        emit(app, "Chat logging disabled.", "warning")
    elif subcmd in ("status", "info"):
        emit(app, f"Logging {logger.get_status()}", "info")
    else:
        emit(app, f"Unknown /log option: '{escape(subcmd)}'. Usage: /log [on|off|status]", "error")


async def command_macro(app: App, args: list[str]):
    """Manages custom macros (Usage: /macro [list|set <name> <template>|del <name>])."""
    macros = getattr(app, "macros", None)
    if not macros:
        emit(app, "Macro manager not available.", "error")
        return

    subcmd = args[0].lower() if args else "list"
    if subcmd in ("list", "show"):
        all_macros = macros.list_macros()
        if not all_macros:
            emit(app, "No macros currently defined.", "warning")
            return
        emit(app, "[bold cyan]Defined Macros:[/]")
        for name, template in sorted(all_macros.items()):
            emit(app, f"  [bold green]/{escape(name)}[/] -> [white]{escape(template)}[/]")
    elif subcmd in ("set", "add"):
        if len(args) < 3:
            emit(app, "Usage: /macro set <name> <expansion template>", "error")
            return
        name, template = args[1], " ".join(args[2:])
        macros.set_macro(name, template)
        emit(app, f"Macro [bold green]/{escape(name)}[/] set to: [white]{escape(template)}[/]", "success")
    elif subcmd in ("del", "delete", "remove"):
        if len(args) < 2:
            emit(app, "Usage: /macro del <name>", "error")
            return
        name = args[1]
        if macros.remove_macro(name):
            emit(app, f"Macro [bold green]/{escape(name)}[/] removed.", "success")
        else:
            emit(app, f"Macro [white]/{escape(name)}[/] not found.", "warning")
    else:
        emit(app, f"Unknown /macro action: '{escape(subcmd)}'. Usage: /macro [list|set <name> <template>|del <name>]", "error")


async def command_notify(app: App, args: list[str]):
    """Manages notifications and keyword alerts (Usage: /notify [on|off|sound|watch <word>|unwatch <word>|list|test])."""
    mgr = getattr(app, "notifications", None)
    if not mgr:
        emit(app, "Notification manager is not available.", "error")
        return

    subcmd = args[0].lower() if args else "status"
    if subcmd == "on":
        mgr.enabled = True
        emit(app, "Notifications enabled.", "success")
    elif subcmd == "off":
        mgr.enabled = False
        emit(app, "Notifications disabled.", "warning")
    elif subcmd == "sound":
        mode = args[1].lower() if len(args) > 1 else ("off" if mgr.sound else "on")
        mgr.sound = (mode == "on")
        emit(app, f"Notification sound set to: {'ON' if mgr.sound else 'OFF'}", "success")
    elif subcmd in ("watch", "add"):
        if len(args) < 2:
            emit(app, "Usage: /notify watch <keyword>", "error")
            return
        kw = args[1]
        if mgr.add_keyword(kw):
            emit(app, f"Now watching keyword: [bold cyan]{escape(kw)}[/]", "success")
        else:
            emit(app, f"Keyword [bold cyan]{escape(kw)}[/] is already being watched.", "warning")
    elif subcmd in ("unwatch", "del", "remove"):
        if len(args) < 2:
            emit(app, "Usage: /notify unwatch <keyword>", "error")
            return
        kw = args[1]
        if mgr.remove_keyword(kw):
            emit(app, f"Removed watched keyword: [bold cyan]{escape(kw)}[/]", "success")
        else:
            emit(app, f"Keyword [bold cyan]{escape(kw)}[/] was not watched.", "warning")
    elif subcmd == "list":
        kws = mgr.list_keywords()
        if not kws:
            emit(app, "No keywords currently watched.", "warning")
        else:
            emit(app, f"Watched keywords: [bold cyan]{escape(', '.join(kws))}[/]")
    elif subcmd == "test":
        test_msg = " ".join(args[1:]) if len(args) > 1 else "This is a test notification."
        mgr.notify(test_msg, title="Test Notification")
        emit(app, "Sent test notification.", "info")
    elif subcmd in ("status", "info"):
        emit(app, f"Notifications: {mgr.get_status()}")
    else:
        emit(app, f"Unknown option '{escape(subcmd)}'. Usage: /notify [on|off|sound|watch <word>|unwatch <word>|list|test]", "error")


async def command_trigger(app: App, args: list[str]):
    """Manages event-driven triggers (Usage: /trigger [list|add <pattern> => <action>|del <id>|toggle <id>])."""
    scripts = getattr(app, "scripts", None)
    if not scripts:
        emit(app, "Script engine not available.", "error")
        return

    subcmd = args[0].lower() if args else "list"
    if subcmd in ("list", "show"):
        triggers = scripts.list_triggers()
        if not triggers:
            emit(app, "No triggers registered.", "warning")
            return
        emit(app, "[bold cyan]Active Triggers:[/]")
        for t in triggers:
            status = "[green]ON[/]" if t.enabled else "[red]OFF[/]"
            emit(app, f"  #{t.id} [{status}] [yellow]{escape(t.pattern)}[/] => [white]{escape(t.action)}[/]")
    elif subcmd in ("add", "new"):
        full_def = " ".join(args[1:])
        if "=>" not in full_def:
            emit(app, "Usage: /trigger add <pattern> => <action>", "error")
            return
        pattern_str, action_str = (s.strip() for s in full_def.split("=>", 1))
        if not pattern_str or not action_str:
            emit(app, "Both pattern and action must be specified.", "error")
            return
        try:
            tid = scripts.add_trigger(pattern_str, action_str)
            emit(app, f"Trigger #{tid} created: [yellow]{escape(pattern_str)}[/] => [white]{escape(action_str)}[/]", "success")
        except Exception as e:
            emit(app, f"Invalid regular expression: {escape(str(e))}", "error")
    elif subcmd in ("del", "delete", "remove"):
        if len(args) < 2 or not args[1].isdigit():
            emit(app, "Usage: /trigger del <id>", "error")
            return
        tid = int(args[1])
        if scripts.remove_trigger(tid):
            emit(app, f"Trigger #{tid} deleted.", "success")
        else:
            emit(app, f"Trigger #{tid} not found.", "warning")
    elif subcmd in ("toggle", "enable", "disable"):
        if len(args) < 2 or not args[1].isdigit():
            emit(app, "Usage: /trigger toggle <id>", "error")
            return
        tid = int(args[1])
        state = scripts.toggle_trigger(tid)
        if state is not None:
            emit(app, f"Trigger #{tid} is now {'ENABLED' if state else 'DISABLED'}.", "success")
        else:
            emit(app, f"Trigger #{tid} not found.", "warning")
    else:
        emit(app, f"Unknown /trigger command: '{escape(subcmd)}'. Usage: /trigger [list|add <pattern> => <action>|del <id>|toggle <id>]", "error")


async def command_ticker(app: App, args: list[str]):
    """Manages repeating timed tasks (Usage: /ticker [list|add <seconds> <command>|del <id>])."""
    scripts = getattr(app, "scripts", None)
    if not scripts:
        emit(app, "Script engine not available.", "error")
        return

    subcmd = args[0].lower() if args else "list"
    if subcmd in ("list", "show"):
        tickers = scripts.list_tickers()
        if not tickers:
            emit(app, "No tickers currently running.", "warning")
            return
        emit(app, "[bold cyan]Active Tickers:[/]")
        for t in tickers:
            emit(app, f"  #{t.id} [yellow]Every {t.interval}s[/] => [white]{escape(t.command)}[/]")
    elif subcmd in ("add", "start"):
        if len(args) < 3:
            emit(app, "Usage: /ticker add <seconds> <command>", "error")
            return
        try:
            interval = float(args[1])
            if interval <= 0:
                raise ValueError
        except ValueError:
            emit(app, f"Invalid interval: '{escape(args[1])}'. Must be a positive number of seconds.", "error")
            return
        command = " ".join(args[2:])
        tid = scripts.add_ticker(interval, command)
        emit(app, f"Ticker #{tid} started (every {interval}s): [white]{escape(command)}[/]", "success")
    elif subcmd in ("del", "stop", "remove"):
        if len(args) < 2 or not args[1].isdigit():
            emit(app, "Usage: /ticker del <id>", "error")
            return
        tid = int(args[1])
        if scripts.remove_ticker(tid):
            emit(app, f"Ticker #{tid} stopped.", "success")
        else:
            emit(app, f"Ticker #{tid} not found.", "warning")
    else:
        emit(app, f"Unknown /ticker command: '{escape(subcmd)}'. Usage: /ticker [list|add <seconds> <command>|del <id>]", "error")


async def command_status(app: App, args: list[str]):
    """Displays comprehensive client telemetry or toggles the status bar (Usage: /status [bar [toggle|on|off]])."""
    if args and args[0].lower() == "bar":
        try:
            from ui.status_bar import StatusBar
            bar = app.query_one(StatusBar)
        except Exception:
            bar = None
        if not bar:
            emit(app, "Status bar widget is not loaded.", "warning")
            return
        action = args[1].lower() if len(args) > 1 else "toggle"
        if action in ("toggle", "switch"):
            visible = bar.toggle()
            emit(app, f"Status bar is now {'shown' if visible else 'hidden'}.", "success")
        elif action in ("on", "show"):
            bar.remove_class("hidden")
            emit(app, "Status bar shown.", "success")
        elif action in ("off", "hide"):
            bar.add_class("hidden")
            emit(app, "Status bar hidden.", "warning")
        else:
            emit(app, "Usage: /status bar [toggle|on|off]", "error")
        return

    emit(app, "[bold cyan]═══ MCP Client Status ═══[/]")

    mgr = getattr(app, "server_manager", None)
    if mgr:
        servers = mgr.list_servers()
        total = len(servers)
        connected = sum(1 for s in servers if s.get("status") == "connected")
        tool_cnt = len(mgr.get_all_tools())
        res_cnt = len(mgr.get_all_resources()) if hasattr(mgr, "get_all_resources") else 0
        prompt_cnt = len(mgr.get_all_prompts()) if hasattr(mgr, "get_all_prompts") else 0
        color = "bold green" if connected > 0 else ("bold yellow" if total > 0 else "dim")
        emit(app, f"  [{color}]● MCP Servers:[/] {connected}/{total} connected ({tool_cnt} tools, {res_cnt} resources, {prompt_cnt} prompts)")
    else:
        emit(app, "  [dim]● MCP Servers:[/] Unavailable")

    agent = getattr(app, "llm_agent", None)
    if agent and getattr(agent.config, "enabled", False):
        key_src = agent.get_api_key_source() if hasattr(agent, "get_api_key_source") else "unknown"
        emit(app, f"  [bold magenta]● LLM Assistant:[/] {escape(agent.config.provider)}/{escape(agent.config.model)} (key: {escape(key_src)})")
    else:
        emit(app, "  [dim]● LLM Assistant:[/] Disabled")

    logger = getattr(app, "logger", None)
    if logger and logger.enabled:
        emit(app, f"  [cyan]● Logger:[/] Enabled (level: {logger.level}, dir: {logger.log_dir})")
    else:
        emit(app, "  [dim]● Logger:[/] Disabled")

    notify = getattr(app, "notifications", None)
    if notify and notify.enabled:
        sound_str = " (sound ON)" if notify.sound else " (sound OFF)"
        emit(app, f"  [magenta]● Notifications:[/] Enabled{sound_str} | Watched: {len(notify.list_keywords())}")
    else:
        emit(app, "  [dim]● Notifications:[/] Disabled")

    macros = getattr(app, "macros", None)
    emit(app, f"  [green]● Macros:[/] {len(macros.list_macros()) if macros else 0} registered")

    scripts = getattr(app, "scripts", None)
    if scripts:
        emit(app, f"  [yellow]● Automation:[/] {len(scripts.list_triggers())} triggers, {len(scripts.list_tickers())} active tickers")

    emit(app, "[bold cyan]═════════════════════════[/]")


async def command_search(app: App, args: list[str]):
    """Searches past scrollback messages (Usage: /search <query> or /find <query>)."""
    if not args:
        emit(app, "Usage: /search <query> (or press Ctrl+F to open the search bar)", "error")
        return

    query = " ".join(args).strip()
    renderer = getattr(app, "renderer", None)
    if not renderer:
        emit(app, "Renderer not available.", "error")
        return

    results = renderer.search_history(query)
    if not results:
        emit(app, f"Search: No matches found for '{escape(query)}'.", "warning")
    else:
        emit(app, f"[bold cyan]Search results for '[yellow]{escape(query)}[/]' ({len(results)} matches):[/]")
        for entry in results:
            emit(app, f"  [dim]({entry.timestamp.strftime('%H:%M:%S')})[/dim] {escape(entry.text)}")


async def command_clear(app: App, args: list[str]):
    """Clears the chat log window display (Usage: /clear)."""
    renderer = getattr(app, "renderer", None)
    if renderer:
        renderer.clear_display()
    else:
        app.query_one("#chat_window").clear()
