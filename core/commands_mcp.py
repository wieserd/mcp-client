"""MCP server, tool, resource, prompt, and sidebar slash commands."""

from __future__ import annotations
import json
from rich.markup import escape
from textual.app import App

from core.command_utils import emit, refresh_sidebar


async def command_servers(app: App, args: list[str]):
    """Manages AI Model Context Protocol (MCP) servers (Usage: /servers [list|start <n>|stop <n>|add <n> <cmd|url> [args...|--sse]|logs <n> [lines]|toggle])."""
    mgr = getattr(app, "server_manager", None)
    if not mgr:
        emit(app, "MCP Server Manager is not available.", "error")
        return

    subcmd = args[0].lower() if args else "list"

    if subcmd in ("list", "show"):
        servers = mgr.list_servers()
        if not servers:
            emit(app, "No MCP servers registered. Add one with /servers add <name> <cmd|url> [args...]", "warning")
            return
        emit(app, "[bold cyan]Registered AI MCP Servers:[/]")
        for s in servers:
            status_color = "bold green" if s["status"] == "connected" else ("bold yellow" if s["status"] == "connecting" else "red")
            status_badge = f"[{status_color}]{s['status'].upper()}[/]"
            target = s.get("url") if s.get("transport") in ("http", "streamable_http", "sse") else f"{s['command']} {' '.join(s['args'])}".strip()
            transport_tag = f" [dim]({escape(str(s.get('transport', 'stdio')))})[/dim]"
            emit(app, f"  ● [bold white]{escape(s['name'])}[/] [{status_badge}]{transport_tag} - [yellow]{s['tools_count']} tools[/], [cyan]{s['resources_count']} resources[/] ({escape(str(target))})")
            if s["last_error"]:
                emit(app, f"    [dim red]Error: {escape(str(s['last_error']))}[/dim red]")

    elif subcmd in ("start", "connect"):
        if len(args) < 2:
            emit(app, "Usage: /servers start <server_name>", "error")
            return
        name = args[1]
        session = mgr.get_server(name)
        if not session:
            emit(app, f"MCP server '{escape(name)}' is not registered.", "error")
            return
        emit(app, f"Starting MCP server [bold cyan]{escape(name)}[/]...")
        success = await mgr.start_server(name)
        if success:
            tool_cnt = len(session.tools)
            server_title = session.server_info.get("name", name)
            emit(app, f"MCP server [bold green]{escape(name)}[/] connected! (Server: '{escape(str(server_title))}', Tools: {tool_cnt})", "success")
        else:
            emit(app, f"Failed to start MCP server '{escape(name)}': {escape(str(session.last_error))}", "error")
        refresh_sidebar(app)

    elif subcmd in ("stop", "disconnect"):
        if len(args) < 2:
            emit(app, "Usage: /servers stop <server_name>", "error")
            return
        name = args[1]
        if await mgr.stop_server(name):
            emit(app, f"MCP server [yellow]{escape(name)}[/] stopped.", "warning")
        else:
            emit(app, f"MCP server '{escape(name)}' is not registered.", "error")
        refresh_sidebar(app)

    elif subcmd in ("add", "register"):
        if len(args) < 3:
            emit(app, "Usage: /servers add <name> <command|url> [args...|--sse]", "error")
            return
        name = args[1]
        target = args[2]
        if target.startswith(("http://", "https://")):
            transport = "sse" if "--sse" in args[3:] else "http"
            mgr.register_server(name=name, transport=transport, url=target)
            emit(app, f"Registered remote {transport.upper()} MCP server [bold green]{escape(name)}[/] ({escape(target)}). Type [cyan]/servers start {escape(name)}[/] to connect.", "success")
        else:
            cmd_args = args[3:] if len(args) > 3 else []
            mgr.register_server(name=name, command=target, args=cmd_args)
            emit(app, f"Registered MCP server [bold green]{escape(name)}[/] ({escape(target)} {escape(' '.join(cmd_args))}). Type [cyan]/servers start {escape(name)}[/] to run.", "success")
        refresh_sidebar(app)

    elif subcmd in ("logs", "stderr"):
        if len(args) < 2:
            emit(app, "Usage: /servers logs <server_name> [lines]", "error")
            return
        name = args[1]
        session = mgr.get_server(name)
        if not session:
            emit(app, f"MCP server '{escape(name)}' is not registered.", "error")
            return
        limit = 50
        if len(args) >= 3:
            try:
                limit = int(args[2])
            except ValueError:
                emit(app, f"Invalid line count: '{escape(args[2])}'. Expected an integer.", "error")
                return
        logs = session.get_stderr_logs(limit=limit) if hasattr(session, "get_stderr_logs") else []
        if not logs:
            emit(app, f"No stderr logs captured for MCP server '{escape(name)}'.", "info")
            return
        emit(app, f"[bold cyan]Stderr logs for [white]{escape(name)}[/] (last {len(logs)} lines):[/]")
        for line in logs:
            emit(app, f"  [dim]{escape(line)}[/dim]")

    elif subcmd in ("toggle", "sidebar"):
        await command_sidebar(app, args[1:])

    else:
        emit(app, f"Unknown /servers option: '{escape(subcmd)}'. Usage: /servers [list|start <n>|stop <n>|add <n> <cmd|url> [args...]|logs <n> [lines]|toggle]", "error")


async def command_sidebar(app: App, args: list[str]):
    """Toggles or refreshes the MCP Server & Tool Explorer sidebar (Usage: /sidebar [toggle|refresh])."""
    sidebar = None
    try:
        from ui.server_sidebar import ServerToolsSidebar
        sidebar = app.query_one(ServerToolsSidebar)
    except Exception:
        pass

    subcmd = args[0].lower() if args else "toggle"

    if subcmd in ("toggle", "hide", "show"):
        if sidebar:
            visible = sidebar.toggle()
            emit(app, f"MCP Explorer sidebar is now [bold cyan]{'shown' if visible else 'hidden'}[/].", "success")
        else:
            emit(app, "MCP Explorer sidebar is not available.", "warning")
    elif subcmd in ("refresh", "reload"):
        if sidebar:
            sidebar.refresh_servers()
            emit(app, "MCP Explorer sidebar refreshed.", "success")
        else:
            emit(app, "MCP Explorer sidebar is not available.", "warning")
    else:
        emit(app, f"Unknown /sidebar option: '{escape(subcmd)}'. Usage: /sidebar [toggle|refresh]", "error")


async def command_tools(app: App, args: list[str]):
    """Lists available AI tools across connected MCP servers (Usage: /tools [tool_name])."""
    mgr = getattr(app, "server_manager", None)
    if not mgr:
        emit(app, "MCP Server Manager is not available.", "error")
        return

    all_tools = mgr.get_all_tools()
    if not all_tools:
        emit(app, "No tools available. Ensure an MCP server is started with /servers start <name>.", "warning")
        return

    if args:
        target = args[0].strip()
        matches = mgr.find_all_tools_by_name(target) if hasattr(mgr, "find_all_tools_by_name") else []
        if not matches:
            emit(app, f"Tool '{escape(target)}' not found.", "warning")
            return
        if len(matches) > 1:
            options = ", ".join(f"{escape(s.name)}__{escape(target)}" for s, _ in matches)
            emit(app, f"Tool '[bold yellow]{escape(target)}[/]' exists on multiple servers. Specify a qualified name: [cyan]{options}[/]", "warning")
            return
        session, tool = matches[0]
        emit(app, f"[bold cyan]Tool:[/] [bold yellow]{escape(str(tool.get('name')))}[/] (Server: [green]{escape(session.name)}[/])")
        emit(app, f"  [white]Description:[/] {escape(str(tool.get('description', 'No description.')))}")
        schema = tool.get("inputSchema", {})
        props = schema.get("properties", {})
        req = schema.get("required", [])
        if props:
            emit(app, "  [cyan]Parameters:[/]")
            for p_name, p_info in props.items():
                is_req = "[red]*(required)[/]" if p_name in req else "[dim](optional)[/]"
                p_type = escape(str(p_info.get("type", "any")))
                p_desc = p_info.get("description", "")
                desc_str = f" - {escape(str(p_desc))}" if p_desc else ""
                emit(app, f"    • [bold white]{escape(str(p_name))}[/] ({p_type}) {is_req}{desc_str}")
        else:
            emit(app, "  [dim]No parameters required.[/dim]")
        return

    emit(app, f"[bold cyan]Available MCP Tools ({len(all_tools)}):[/]")
    for t in all_tools:
        srv = escape(str(t.get("_server", "unknown")))
        display_name = t.get("_qualified_name") if t.get("_has_collision") else t.get("name")
        desc = escape(str(t.get("description", "No description.")))
        emit(app, f"  • [bold yellow]{escape(str(display_name))}[/] [dim]({srv})[/dim] - {desc}")
    emit(app, "Type [cyan]/tools <tool_name>[/] for schema details or [cyan]/call <tool_name> [args][/] to execute.")


async def command_call(app: App, args: list[str]):
    """Calls an MCP tool by name with optional JSON arguments (Usage: /call <tool_name> [json_arguments])."""
    renderer = getattr(app, "renderer", None)
    mgr = getattr(app, "server_manager", None)
    if not mgr:
        emit(app, "MCP Server Manager is not available.", "error")
        return
    if not args:
        emit(app, 'Usage: /call <tool_name> [{"param": "value"}]', "error")
        return

    tool_name = args[0]
    json_str = " ".join(args[1:]).strip() if len(args) > 1 else "{}"
    try:
        arguments = json.loads(json_str) if json_str else {}
        if not isinstance(arguments, dict):
            emit(app, 'Arguments must be a valid JSON dictionary object, e.g. {"path": "/tmp"}', "error")
            return
    except json.JSONDecodeError as e:
        emit(app, f"Invalid JSON arguments: {escape(str(e))}", "error")
        return

    emit(app, f"[cyan]Executing MCP tool[/] [bold yellow]{escape(tool_name)}[/] with args: [dim]{escape(json.dumps(arguments))}[/]...")
    try:
        result = await mgr.call_tool(tool_name, arguments)
        if bool(result.get("isError", False)):
            emit(app, f"[bold red]✖ Tool error from {escape(tool_name)}:[/]")
        else:
            emit(app, f"[bold green]✔ Result from {escape(tool_name)}:[/]")
        content_items = result.get("content", [])
        if not content_items:
            emit(app, "  [dim](Empty response)[/dim]")
        for item in content_items:
            item_type = item.get("type") if isinstance(item, dict) else None
            if item_type == "text":
                raw_text = item.get("text", "")
                emit(app, f"  {escape(raw_text)}")
                if renderer and hasattr(renderer, "run_incoming_hooks"):
                    renderer.run_incoming_hooks(raw_text)
            elif item_type == "image":
                mime = escape(str(item.get("mimeType", "image/unknown")))
                emit(app, f"  [magenta][Image: {mime}, {len(item.get('data', ''))} base64 chars][/]")
            elif item_type == "resource":
                res = item.get("resource", {}) if isinstance(item.get("resource"), dict) else {}
                uri = escape(str(res.get("uri", "")))
                mime = escape(str(res.get("mimeType", "")))
                mime_info = f" ({mime})" if mime else ""
                emit(app, f"  [cyan][Resource: {uri}{mime_info}][/]")
                if "text" in res:
                    emit(app, f"    {escape(str(res['text']))}")
                elif "blob" in res:
                    emit(app, f"    [dim](blob: {len(str(res['blob']))} base64 chars)[/dim]")
            else:
                emit(app, f"  [dim]{escape(str(item))}[/dim]")
    except Exception as e:
        emit(app, f"[bold red]Tool execution failed: {escape(str(e))}[/]")


async def command_resources(app: App, args: list[str]):
    """Lists available MCP resources across connected servers (Usage: /resources)."""
    mgr = getattr(app, "server_manager", None)
    if not mgr:
        emit(app, "MCP Server Manager is not available.", "error")
        return

    resources = mgr.get_all_resources()
    if not resources:
        emit(app, "No resources available. Ensure an MCP server with resources is connected.", "warning")
        return

    emit(app, f"[bold cyan]Available MCP Resources ({len(resources)}):[/]")
    for r in resources:
        srv = escape(str(r.get("_server", "unknown")))
        uri = escape(str(r.get("uri", "")))
        name = escape(str(r.get("name", uri)))
        mime = r.get("mimeType", "")
        desc = r.get("description", "")
        mime_str = f" [dim][{escape(str(mime))}][/dim]" if mime else ""
        desc_str = f" - {escape(str(desc))}" if desc else ""
        emit(app, f"  • [bold magenta]{name}[/] ({uri}){mime_str} [dim]({srv})[/dim]{desc_str}")
    emit(app, "Type [cyan]/read <uri>[/] to read a resource.")


async def command_read(app: App, args: list[str]):
    """Reads an MCP resource by URI (Usage: /read <uri>)."""
    mgr = getattr(app, "server_manager", None)
    if not mgr:
        emit(app, "MCP Server Manager is not available.", "error")
        return
    if not args:
        emit(app, "Usage: /read <resource_uri>", "error")
        return

    uri = args[0]
    try:
        result = await mgr.read_resource(uri)
        contents = result.get("contents", [])
        if not contents:
            emit(app, f"Resource '{escape(uri)}' returned empty contents.", "warning")
            return
        emit(app, f"[bold cyan]Resource:[/] [bold magenta]{escape(uri)}[/]")
        for item in contents:
            mime = item.get("mimeType", "")
            if mime:
                emit(app, f"  [dim]mimeType: {escape(str(mime))}[/dim]")
            if "text" in item:
                emit(app, f"  {escape(str(item['text']))}")
            elif "blob" in item:
                emit(app, f"  [dim](Binary blob: {len(str(item['blob']))} base64 chars)[/dim]")
            else:
                emit(app, f"  [dim]{escape(str(item))}[/dim]")
    except Exception as e:
        emit(app, f"Failed to read resource '{escape(uri)}': {escape(str(e))}", "error")


async def command_prompts(app: App, args: list[str]):
    """Lists or retrieves MCP prompt templates (Usage: /prompts [prompt_name] [json_arguments])."""
    mgr = getattr(app, "server_manager", None)
    if not mgr:
        emit(app, "MCP Server Manager is not available.", "error")
        return

    if not args:
        prompts = mgr.get_all_prompts()
        if not prompts:
            emit(app, "No prompts available. Ensure an MCP server with prompts is connected.", "warning")
            return
        emit(app, f"[bold cyan]Available MCP Prompts ({len(prompts)}):[/]")
        for p in prompts:
            srv = escape(str(p.get("_server", "unknown")))
            name = escape(str(p.get("name", "")))
            desc = escape(str(p.get("description", "No description.")))
            emit(app, f"  • [bold yellow]{name}[/] [dim]({srv})[/dim] - {desc}")
        emit(app, "Type [cyan]/prompts <name> [json_args][/] to inspect a prompt template.")
        return

    prompt_name = args[0]
    json_str = " ".join(args[1:]).strip() if len(args) > 1 else "{}"
    try:
        arguments = json.loads(json_str) if json_str else {}
        if not isinstance(arguments, dict):
            emit(app, "Prompt arguments must be a valid JSON object.", "error")
            return
    except json.JSONDecodeError as e:
        emit(app, f"Invalid JSON arguments: {escape(str(e))}", "error")
        return

    try:
        res = await mgr.get_prompt(prompt_name, arguments)
        emit(app, f"[bold cyan]Prompt:[/] [bold yellow]{escape(prompt_name)}[/]")
        if res.get("description"):
            emit(app, f"  [dim]{escape(str(res['description']))}[/dim]")
        messages = res.get("messages", [])
        if not messages:
            emit(app, "  [dim](No messages returned)[/dim]")
        for msg in messages:
            role = escape(str(msg.get("role", "user")))
            content = msg.get("content", {})
            if isinstance(content, dict) and content.get("type") == "text":
                emit(app, f"  [bold green]{role}:[/] {escape(str(content.get('text', '')))}")
            else:
                emit(app, f"  [bold green]{role}:[/] {escape(str(content))}")
    except Exception as e:
        emit(app, f"Failed to get prompt '{escape(prompt_name)}': {escape(str(e))}", "error")


async def command_roots(app: App, args: list[str]):
    """Manages declared MCP filesystem roots (Usage: /roots [list|add <path>|del <path>])."""
    mgr = getattr(app, "server_manager", None)
    if not mgr:
        emit(app, "MCP Server Manager is not available.", "error")
        return

    subcmd = args[0].lower() if args else "list"
    if subcmd in ("list", "show"):
        roots = mgr.list_roots()
        if not roots:
            emit(app, "No MCP roots configured. Add one with /roots add <path>.", "warning")
            return
        emit(app, f"[bold cyan]Declared MCP Roots ({len(roots)}):[/]")
        for r in roots:
            emit(app, f"  • [bold white]{escape(r['name'])}[/] — [dim]{escape(r['uri'])}[/dim]")
    elif subcmd in ("add", "set"):
        if len(args) < 2:
            emit(app, "Usage: /roots add <path_or_file_uri>", "error")
            return
        entry = await mgr.add_root(" ".join(args[1:]))
        emit(app, f"Added MCP root [bold green]{escape(entry['uri'])}[/].", "success")
    elif subcmd in ("del", "delete", "remove"):
        if len(args) < 2:
            emit(app, "Usage: /roots del <path_or_file_uri>", "error")
            return
        target = " ".join(args[1:])
        if await mgr.remove_root(target):
            emit(app, f"Removed MCP root [yellow]{escape(target)}[/].", "success")
        else:
            emit(app, f"Root '{escape(target)}' not found.", "warning")
    else:
        emit(app, f"Unknown /roots option: '{escape(subcmd)}'. Usage: /roots [list|add <path>|del <path>]", "error")
