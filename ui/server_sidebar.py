"""Interactive MCP Server and Tool Explorer sidebar widget using Textual Tree."""

from __future__ import annotations
from typing import Any
from textual.containers import Vertical
from textual.widgets import Static, Tree


class ServerToolsSidebar(Vertical):
    """Sidebar displaying registered MCP servers, status, and interactive tools/resources/prompts."""

    DEFAULT_CSS = """
    ServerToolsSidebar {
        width: 34;
        height: 1fr;
        background: #141419;
        border: round #3b4252;
        padding: 0 1;
    }
    ServerToolsSidebar.hidden {
        display: none;
    }
    #server_sidebar_header {
        color: #88c0d0;
        text-style: bold;
        border-bottom: solid #434c5e;
        margin-bottom: 1;
        height: auto;
        text-align: center;
    }
    #server_sidebar_tree {
        height: 1fr;
        background: transparent;
        scrollbar-gutter: stable;
    }
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_snapshot: tuple[Any, ...] = ()

    def compose(self):
        yield Static("MCP Explorer (0)", id="server_sidebar_header")
        tree: Tree[dict[str, Any]] = Tree("MCP Servers", id="server_sidebar_tree")
        tree.show_root = False
        yield tree

    def on_mount(self) -> None:
        self.refresh_servers()

    def _build_snapshot(self, mgr: Any, server_list: list[dict[str, Any]]) -> tuple[Any, ...]:
        """Builds a hashable state snapshot to avoid unnecessary tree rebuilds."""
        all_tools = mgr.get_all_tools() if hasattr(mgr, "get_all_tools") else []
        colliding = frozenset(
            t.get("name", "") for t in all_tools if t.get("_has_collision")
        )
        entries = []
        for s in server_list:
            name = s.get("name", "unknown")
            status = s.get("status", "stopped")
            session = mgr.get_server(name)
            if session and status == "connected":
                tools = tuple(t.get("name", "") for t in session.tools)
                resources = tuple(r.get("uri", "") for r in session.resources)
                prompts = tuple(p.get("name", "") for p in session.prompts)
                entries.append((name, status, tools, resources, prompts))
            else:
                entries.append((name, status, s.get("last_error") or ""))
        return (colliding, tuple(entries))

    def refresh_servers(self) -> None:
        """Fetches active server metadata from the MCP server manager and refreshes the Tree."""
        try:
            header = self.query_one("#server_sidebar_header", Static)
            tree = self.query_one("#server_sidebar_tree", Tree)
        except Exception:
            return

        mgr = getattr(self.app, "server_manager", None)
        if not mgr:
            header.update("MCP Explorer (0)")
            return

        server_list = mgr.list_servers()
        header.update(f"MCP Explorer ({len(server_list)})")

        snapshot = self._build_snapshot(mgr, server_list)
        if snapshot == self._last_snapshot:
            return
        self._last_snapshot = snapshot

        colliding_names = snapshot[0]
        tree.clear()

        if not server_list:
            tree.root.add_leaf("No MCP servers registered")
            tree.root.add_leaf("/servers add <n> <cmd|url>")
            tree.root.expand()
            return

        for s in server_list:
            status = s.get("status", "stopped")
            name = s.get("name", "unknown")

            if status == "connected":
                label = f"[bold green]●[/] [bold white]{name}[/] [green]✓[/]"
            elif status == "connecting":
                label = f"[bold yellow]●[/] [bold white]{name}[/] [yellow]…[/]"
            elif status == "error":
                label = f"[bold red]●[/] [bold white]{name}[/] [red]✗[/]"
            else:
                label = f"[dim]○[/] [dim white]{name}[/] [dim]off[/]"

            server_node = tree.root.add(
                label,
                data={"kind": "server", "name": name, "status": status},
                expand=(status == "connected"),
            )

            session = mgr.get_server(name)
            if session and status == "connected":
                if session.tools:
                    tools_branch = server_node.add(
                        f"[bold #81a1c1]Tools ({len(session.tools)})[/]",
                        expand=True,
                    )
                    for tool in session.tools:
                        t_name = tool.get("name", "unnamed")
                        call_name = f"{name}__{t_name}" if t_name in colliding_names else t_name
                        tools_branch.add_leaf(
                            f"[cyan]•[/] {t_name}",
                            data={
                                "kind": "tool",
                                "server": name,
                                "name": t_name,
                                "call_name": call_name,
                                "description": tool.get("description", ""),
                            },
                        )

                if session.resources:
                    res_branch = server_node.add(
                        f"[bold #b48ead]Resources ({len(session.resources)})[/]",
                        expand=True,
                    )
                    for res in session.resources:
                        uri = res.get("uri", "")
                        res_branch.add_leaf(
                            f"[magenta]•[/] {uri}",
                            data={"kind": "resource", "server": name, "uri": uri},
                        )

                if session.prompts:
                    prompts_branch = server_node.add(
                        f"[bold #ebcb8b]Prompts ({len(session.prompts)})[/]",
                        expand=True,
                    )
                    for p in session.prompts:
                        p_name = p.get("name", "")
                        prompts_branch.add_leaf(
                            f"[yellow]•[/] {p_name}",
                            data={"kind": "prompt", "server": name, "name": p_name},
                        )
            elif status == "error":
                err = s.get("last_error") or "Unknown error"
                short_err = err[:40] + "..." if len(err) > 40 else err
                server_node.add_leaf(f"[dim red]{short_err}[/]")
                server_node.expand()
            elif status == "stopped":
                server_node.add_leaf(
                    f"[dim]/servers start {name}[/]",
                    data={"kind": "start_server", "name": name},
                )

        tree.root.expand()

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        """Prefills the command input when a tool, resource, prompt, or server action is selected."""
        data = event.node.data
        if not isinstance(data, dict):
            return

        kind = data.get("kind")
        prefill: str | None = None
        if kind == "tool":
            prefill = f"/call {data.get('call_name') or data.get('name')} {{}}"
        elif kind == "resource":
            prefill = f"/read {data.get('uri', '')}"
        elif kind == "prompt":
            prefill = f"/prompts {data.get('name', '')}"
        elif kind == "start_server":
            prefill = f"/servers start {data.get('name', '')}"

        if prefill:
            try:
                inp = self.app.query_one("#input_bar")
                inp.value = prefill
                inp.cursor_position = len(prefill)
                inp.focus()
            except Exception:
                pass

    def toggle(self) -> bool:
        """Toggles sidebar visibility and returns new visibility state."""
        self.toggle_class("hidden")
        return not self.has_class("hidden")

    def get_servers(self) -> list[str]:
        """Returns list of registered server names."""
        mgr = getattr(self.app, "server_manager", None)
        return list(mgr.servers.keys()) if mgr else []
