"""Manager for multiple concurrent Model Context Protocol (MCP) server sessions."""

from __future__ import annotations
import asyncio
from pathlib import Path
from typing import Any
from core.mcp_client import MCPClientSession


def _normalize_root(path_or_uri: str) -> dict[str, str]:
    raw = path_or_uri.strip()
    if raw.startswith("file://"):
        name = Path(raw[7:]).name or raw
        return {"uri": raw, "name": name}
    resolved = Path(raw).expanduser().resolve()
    return {"uri": resolved.as_uri(), "name": resolved.name or str(resolved)}


class MCPServerManager:
    """Manages lifecycle and tool routing across multiple MCP servers."""

    def __init__(
        self,
        roots: list[str] | None = None,
        on_progress: Any = None,
        on_log: Any = None,
        on_elicitation: Any = None,
        on_sampling: Any = None,
    ):
        self.servers: dict[str, MCPClientSession] = {}
        self.roots: list[dict[str, str]] = [_normalize_root(r) for r in (roots or []) if str(r).strip()]
        self.on_progress = on_progress
        self.on_log = on_log
        self.on_elicitation = on_elicitation
        self.on_sampling = on_sampling

    def list_roots(self) -> list[dict[str, str]]:
        return list(self.roots)

    async def set_roots(self, roots: list[dict[str, str]]) -> None:
        self.roots = list(roots)
        await asyncio.gather(*(s.set_roots(self.roots) for s in self.servers.values()), return_exceptions=True)

    async def add_root(self, path_or_uri: str) -> dict[str, str]:
        entry = _normalize_root(path_or_uri)
        if not any(r["uri"] == entry["uri"] for r in self.roots):
            self.roots.append(entry)
            await asyncio.gather(*(s.set_roots(self.roots) for s in self.servers.values()), return_exceptions=True)
        return entry

    async def remove_root(self, path_or_uri: str) -> bool:
        target = _normalize_root(path_or_uri)["uri"]
        new_roots = [r for r in self.roots if r["uri"] != target]
        if len(new_roots) == len(self.roots):
            return False
        self.roots = new_roots
        await asyncio.gather(*(s.set_roots(self.roots) for s in self.servers.values()), return_exceptions=True)
        return True

    def register_server(
        self,
        name: str,
        command: str = "python3",
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        transport: str = "stdio",
        url: str | None = None,
        headers: dict[str, str] | None = None,
        http_client: Any = None,
        oauth_manager: Any = None,
    ) -> MCPClientSession:
        """Registers a server definition without immediately starting it."""
        if cwd is None:
            cwd = str(Path(__file__).resolve().parent.parent)
        session = MCPClientSession(
            name=name,
            command=command,
            args=args,
            env=env,
            cwd=cwd,
            transport=transport,
            url=url,
            headers=headers,
            http_client=http_client,
            roots=self.roots,
            on_progress=self.on_progress,
            on_log=self.on_log,
            on_elicitation=self.on_elicitation,
            on_sampling=self.on_sampling,
            oauth_manager=oauth_manager,
        )
        self.servers[name] = session
        return session

    async def start_server(self, name: str) -> bool:
        """Starts an existing registered server."""
        session = self.servers.get(name)
        if not session:
            return False
        return await session.start()

    async def stop_server(self, name: str) -> bool:
        """Stops a running server."""
        session = self.servers.get(name)
        if not session:
            return False
        await session.stop()
        return True

    async def stop_all(self) -> None:
        """Stops all running MCP servers."""
        stop_tasks = [session.stop() for session in self.servers.values()]
        if stop_tasks:
            await asyncio.gather(*stop_tasks, return_exceptions=True)

    def get_server(self, name: str) -> MCPClientSession | None:
        """Gets a server session by name."""
        return self.servers.get(name)

    def list_servers(self) -> list[dict[str, Any]]:
        """Returns status metadata for all registered servers."""
        info_list = []
        for name, s in self.servers.items():
            info_list.append({
                "name": name,
                "status": s.status,
                "transport": getattr(s, "transport_type", "stdio"),
                "url": getattr(s, "url", ""),
                "command": s.command,
                "args": s.args,
                "tools_count": len(s.tools),
                "resources_count": len(s.resources),
                "prompts_count": len(s.prompts),
                "server_info": s.server_info,
                "last_error": s.last_error,
            })
        return info_list

    def get_all_tools(self) -> list[dict[str, Any]]:
        """Returns all tools from all connected servers, annotated with server and collision metadata."""
        all_tools: list[dict[str, Any]] = []
        name_counts: dict[str, int] = {}
        for session in self.servers.values():
            if session.status == "connected":
                for t in session.tools:
                    t_name = t.get("name", "")
                    if t_name:
                        name_counts[t_name] = name_counts.get(t_name, 0) + 1

        for server_name, session in self.servers.items():
            if session.status == "connected":
                for t in session.tools:
                    tool_copy = dict(t)
                    t_name = t.get("name", "")
                    tool_copy["_server"] = server_name
                    tool_copy["_qualified_name"] = f"{server_name}__{t_name}" if t_name else ""
                    tool_copy["_has_collision"] = name_counts.get(t_name, 0) > 1
                    all_tools.append(tool_copy)
        return all_tools

    def _split_qualified_tool(self, tool_name: str) -> tuple[str, str] | None:
        """Parses a server-qualified tool name ('server__tool' or 'server:tool')."""
        for sep in ("__", ":"):
            if sep in tool_name:
                server_name, raw_name = tool_name.split(sep, 1)
                if server_name in self.servers and raw_name:
                    return server_name, raw_name
        return None

    def find_all_tools_by_name(self, tool_name: str) -> list[tuple[MCPClientSession, dict[str, Any]]]:
        """Finds all connected (session, tool) pairs matching a qualified or unqualified tool name."""
        qualified = self._split_qualified_tool(tool_name)
        if qualified:
            server_name, raw_name = qualified
            session = self.servers.get(server_name)
            if session and session.status == "connected":
                for t in session.tools:
                    if t.get("name") == raw_name:
                        return [(session, t)]
            return []

        matches: list[tuple[MCPClientSession, dict[str, Any]]] = []
        for session in self.servers.values():
            if session.status == "connected":
                for t in session.tools:
                    if t.get("name") == tool_name:
                        matches.append((session, t))
        return matches

    def resolve_tool(self, tool_name: str) -> tuple[MCPClientSession, dict[str, Any]]:
        """Resolves a qualified or unambiguous tool name to (session, tool), raising on missing/ambiguous."""
        matches = self.find_all_tools_by_name(tool_name)
        if not matches:
            raise KeyError(f"Tool '{tool_name}' not found on any connected MCP server.")
        if len(matches) > 1:
            options = ", ".join(f"{s.name}__{tool_name}" for s, _ in matches)
            raise ValueError(
                f"Tool '{tool_name}' is ambiguous across multiple servers. "
                f"Use a qualified name: {options}"
            )
        return matches[0]

    def find_tool(self, tool_name: str) -> tuple[MCPClientSession, dict[str, Any]] | None:
        """Finds which active server provides the specified tool (qualified or unqualified)."""
        matches = self.find_all_tools_by_name(tool_name)
        return matches[0] if matches else None

    async def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Routes a tool call to the appropriate server using qualified or unambiguous tool name."""
        session, tool = self.resolve_tool(tool_name)
        raw_name = tool.get("name", tool_name)
        return await session.call_tool(raw_name, arguments)

    def get_all_resources(self) -> list[dict[str, Any]]:
        """Returns all resources from all connected servers, annotated with server name."""
        all_resources = []
        for server_name, session in self.servers.items():
            if session.status == "connected":
                for r in session.resources:
                    res_copy = dict(r)
                    res_copy["_server"] = server_name
                    all_resources.append(res_copy)
        return all_resources

    def find_resource(self, uri: str) -> tuple[MCPClientSession, dict[str, Any]] | None:
        """Finds which connected server exposes the specified resource URI."""
        for session in self.servers.values():
            if session.status == "connected":
                for r in session.resources:
                    if r.get("uri") == uri:
                        return session, r
        return None

    async def read_resource(self, uri: str, server_name: str | None = None) -> dict[str, Any]:
        """Reads a resource by URI from a matching or explicitly specified connected server."""
        if server_name:
            session = self.servers.get(server_name)
            if not session or session.status != "connected":
                raise KeyError(f"MCP server '{server_name}' is not connected.")
            return await session.read_resource(uri)
        match = self.find_resource(uri)
        if not match:
            raise KeyError(f"Resource '{uri}' not found on any connected MCP server.")
        session, _ = match
        return await session.read_resource(uri)

    def get_all_prompts(self) -> list[dict[str, Any]]:
        """Returns all prompts from all connected servers, annotated with server name."""
        all_prompts = []
        for server_name, session in self.servers.items():
            if session.status == "connected":
                for p in session.prompts:
                    prompt_copy = dict(p)
                    prompt_copy["_server"] = server_name
                    all_prompts.append(prompt_copy)
        return all_prompts

    def find_prompt(self, prompt_name: str) -> tuple[MCPClientSession, dict[str, Any]] | None:
        """Finds which connected server exposes the specified prompt name."""
        for session in self.servers.values():
            if session.status == "connected":
                for p in session.prompts:
                    if p.get("name") == prompt_name:
                        return session, p
        return None

    async def get_prompt(self, prompt_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Gets a prompt template by name from the matching connected server."""
        match = self.find_prompt(prompt_name)
        if not match:
            raise KeyError(f"Prompt '{prompt_name}' not found on any connected MCP server.")
        session, _ = match
        return await session.get_prompt(prompt_name, arguments)
