"""Model Context Protocol (MCP) JSON-RPC client session supporting stdio, HTTP, and SSE transports."""

from __future__ import annotations
import asyncio
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

from core.mcp_transport import (
    DEFAULT_STREAM_LIMIT,
    MCPTransport,
    SSEMCPTransport,
    StdioMCPTransport,
    StreamableHTTPMCPTransport,
)


class MCPClientSession:
    """Manages an active Model Context Protocol (MCP) session with a local or remote server."""

    def __init__(
        self,
        name: str,
        command: str = "python3",
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        stream_limit: int = DEFAULT_STREAM_LIMIT,
        transport: str = "stdio",
        url: str | None = None,
        headers: dict[str, str] | None = None,
        http_client: Any = None,
        roots: list[dict[str, str]] | None = None,
        on_progress: Callable[[str, dict[str, Any]], None] | None = None,
        on_log: Callable[[str, dict[str, Any]], None] | None = None,
        on_elicitation: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        on_sampling: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        oauth_manager: Any = None,
    ):
        self.name = name
        self.command = command
        self.args = args or []
        self.env = env or {}
        self.cwd = cwd
        self.stream_limit = stream_limit
        self.url = url or ""
        self.headers = headers or {}
        self.oauth_manager = oauth_manager

        normalized = (transport or "stdio").lower().replace("-", "_")
        if url and normalized == "stdio":
            normalized = "http"
        self.transport_type = normalized

        self._transport: MCPTransport = self._create_transport(http_client=http_client)

        self._request_id: int = 1
        self._pending_requests: dict[int, asyncio.Future[Any]] = {}
        self._stopping: bool = False

        self.server_info: dict[str, Any] = {}
        self.capabilities: dict[str, Any] = {}
        self.tools: list[dict[str, Any]] = []
        self.resources: list[dict[str, Any]] = []
        self.prompts: list[dict[str, Any]] = []
        self.status: str = "stopped"  # stopped, connecting, connected, error
        self.last_error: str | None = None
        self.roots: list[dict[str, str]] = list(roots) if roots else []
        self.on_progress = on_progress
        self.on_log = on_log
        self.on_elicitation = on_elicitation
        self.on_sampling = on_sampling

    def _create_transport(self, http_client: Any = None) -> MCPTransport:
        if self.transport_type in ("http", "streamable_http"):
            return StreamableHTTPMCPTransport(
                name=self.name,
                url=self.url,
                headers=self.headers,
                http_client=http_client,
                oauth_manager=self.oauth_manager,
            )
        if self.transport_type == "sse":
            return SSEMCPTransport(
                name=self.name,
                url=self.url,
                headers=self.headers,
                http_client=http_client,
            )
        return StdioMCPTransport(
            name=self.name,
            command=self.command,
            args=self.args,
            env=self.env,
            cwd=self.cwd,
            stream_limit=self.stream_limit,
        )

    @property
    def process(self) -> asyncio.subprocess.Process | None:
        """Exposes the underlying subprocess for stdio transports."""
        if isinstance(self._transport, StdioMCPTransport):
            return self._transport.process
        return None

    @property
    def stderr_logs(self) -> deque[str]:
        """Exposes buffered stderr lines for stdio transports."""
        if isinstance(self._transport, StdioMCPTransport):
            return self._transport.stderr_logs
        return deque(maxlen=200)

    def get_stderr_logs(self, limit: int = 50) -> list[str]:
        """Returns the most recent buffered stderr lines from the server process."""
        return self._transport.get_stderr_logs(limit=limit)

    def _handle_transport_error(self, error_msg: str) -> None:
        if self._stopping:
            return
        self.status = "error"
        self.last_error = error_msg
        self._fail_pending_requests(RuntimeError(error_msg))

    def _fail_pending_requests(self, exc: Exception) -> None:
        """Fails all pending request futures with the given exception."""
        for fut in self._pending_requests.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending_requests.clear()

    async def start(self) -> bool:
        """Starts the transport and executes the MCP initialization handshake."""
        if self.status == "connected" and self._transport.is_running():
            return True

        self.status = "connecting"
        self.last_error = None
        self._stopping = False

        try:
            await self._transport.start(
                on_message=self._handle_incoming_message,
                on_error=self._handle_transport_error,
            )
        except Exception as e:
            self.status = "error"
            target = self.url if self.transport_type in ("http", "streamable_http", "sse") else self.command
            self.last_error = f"Failed to start {self.transport_type} server '{target}': {e}"
            await self.stop(status="error")
            return False

        try:
            # Send MCP 'initialize' handshake request (Anthropic MCP standard)
            capabilities: dict[str, Any] = {
                "roots": {"listChanged": True},
            }
            if self.on_sampling is not None:
                capabilities["sampling"] = {}
            init_params = {
                "protocolVersion": "2024-11-05",
                "capabilities": capabilities,
                "clientInfo": {
                    "name": "mcp-terminal-client",
                    "version": "1.0.0",
                },
            }
            init_res = await self.send_request("initialize", init_params, timeout=15.0)
            self.server_info = init_res.get("serverInfo", {})
            self.capabilities = init_res.get("capabilities", {})

            # Send 'notifications/initialized'
            await self.send_notification("notifications/initialized")

            # Fetch available tools, resources, and prompts
            await self.refresh_capabilities()

            self.status = "connected"
            return True
        except Exception as e:
            await asyncio.sleep(0.05)
            self.status = "error"
            self.last_error = f"MCP initialization handshake failed: {e}"
            trailing = self.get_stderr_logs(limit=3)
            if trailing:
                self.last_error += f" | stderr: {' ; '.join(trailing)}"
            await self.stop(status="error")
            return False

    async def stop(self, *, status: str = "stopped") -> None:
        """Gracefully shuts down the server session and transport."""
        self._stopping = True
        self.status = status

        for fut in self._pending_requests.values():
            if not fut.done():
                fut.cancel()
        self._pending_requests.clear()

        await self._transport.stop()

    async def send_request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        """Sends a JSON-RPC 2.0 request and awaits the result."""
        if not self._transport.is_running():
            raise RuntimeError(f"Server '{self.name}' is not running.")

        req_id = self._request_id
        self._request_id += 1

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._pending_requests[req_id] = future

        try:
            await self._transport.send(payload)
        except Exception as e:
            self._pending_requests.pop(req_id, None)
            if not future.done():
                future.set_exception(e)
            raise

        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending_requests.pop(req_id, None)
            raise TimeoutError(f"Request {method} (id={req_id}) timed out after {timeout}s")

    async def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Sends a JSON-RPC 2.0 notification (no response expected)."""
        if not self._transport.is_running():
            return

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        await self._transport.send(payload)

    async def send_response(
        self,
        req_id: Any,
        result: Any = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        """Sends a JSON-RPC 2.0 response to a server-initiated request."""
        if not self._transport.is_running():
            return

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
        }
        if error is not None:
            payload["error"] = error
        else:
            payload["result"] = {} if result is None else result

        await self._transport.send(payload)

    async def _paginated_list(
        self,
        method: str,
        key: str,
        max_pages: int = 50,
        timeout: float = 10.0,
    ) -> list[dict[str, Any]]:
        """Fetches all pages of a cursor-paginated MCP list endpoint."""
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()

        for _ in range(max_pages):
            params = {"cursor": cursor} if cursor is not None else None
            res = await self.send_request(method, params=params, timeout=timeout)
            page_items = res.get(key, []) if isinstance(res, dict) else []
            if isinstance(page_items, list):
                items.extend(page_items)
            next_cursor = res.get("nextCursor") if isinstance(res, dict) else None
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        return items

    async def refresh_tools(self) -> None:
        """Fetches all tools from the server following cursor pagination."""
        try:
            self.tools = await self._paginated_list("tools/list", "tools")
        except Exception:
            self.tools = []

    async def refresh_resources(self) -> None:
        """Fetches all resources from the server following cursor pagination."""
        try:
            self.resources = await self._paginated_list("resources/list", "resources")
        except Exception:
            self.resources = []

    async def refresh_prompts(self) -> None:
        """Fetches all prompts from the server following cursor pagination."""
        try:
            self.prompts = await self._paginated_list("prompts/list", "prompts")
        except Exception:
            self.prompts = []

    async def refresh_capabilities(self) -> None:
        """Fetches active tools, resources, and prompts from the server."""
        await self.refresh_tools()
        await self.refresh_resources()
        await self.refresh_prompts()

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Calls an MCP tool by name with arguments."""
        params = {
            "name": name,
            "arguments": arguments or {},
        }
        return await self.send_request("tools/call", params)

    async def read_resource(self, uri: str) -> dict[str, Any]:
        """Reads an MCP resource by URI."""
        return await self.send_request("resources/read", {"uri": uri})

    async def set_roots(self, roots: list[dict[str, str]]) -> None:
        """Updates declared workspace roots and notifies connected servers."""
        self.roots = list(roots)
        if self.status == "connected" and self._transport.is_running():
            await self.send_notification("notifications/roots/list_changed")

    async def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Gets a prompt template from the server."""
        return await self.send_request("prompts/get", {"name": name, "arguments": arguments or {}})

    async def _handle_incoming_message(self, data: dict[str, Any]) -> None:
        """Dispatches an incoming JSON-RPC response, server request, or notification."""
        if not isinstance(data, dict):
            return

        has_id = "id" in data and data.get("id") is not None
        method = data.get("method")

        # 1. Response to a client-initiated request
        if has_id and not method:
            req_id = data["id"]
            if req_id in self._pending_requests:
                fut = self._pending_requests.pop(req_id)
                if not fut.done():
                    if "error" in data:
                        err = data["error"]
                        msg = err.get("message", "Unknown JSON-RPC error")
                        fut.set_exception(RuntimeError(f"MCP Error ({err.get('code')}): {msg}"))
                    else:
                        fut.set_result(data.get("result", {}))
            return

        # 2. Server-initiated request
        if has_id and method:
            req_id = data["id"]
            if method == "ping":
                await self.send_response(req_id, result={})
            elif method == "roots/list":
                await self.send_response(req_id, result={"roots": list(self.roots)})
            elif method == "elicitation/create":
                if self.on_elicitation:
                    res = await self.on_elicitation(self.name, data.get("params") or {})
                    await self.send_response(req_id, result=res)
                else:
                    await self.send_response(req_id, result={"action": "decline"})
            elif method == "sampling/createMessage":
                if self.on_sampling:
                    try:
                        res = await self.on_sampling(self.name, data.get("params") or {})
                        await self.send_response(req_id, result=res)
                    except Exception as e:
                        await self.send_response(req_id, error={"code": -32000, "message": str(e)})
                else:
                    await self.send_response(
                        req_id,
                        error={"code": -32601, "message": "Sampling is disabled on this client."},
                    )
            else:
                await self.send_response(
                    req_id,
                    error={"code": -32601, "message": f"Method '{method}' not supported by client."},
                )
            return

        # 3. Server-initiated notification
        if method == "notifications/tools/list_changed":
            asyncio.create_task(self.refresh_tools())
        elif method == "notifications/resources/list_changed":
            asyncio.create_task(self.refresh_resources())
        elif method == "notifications/prompts/list_changed":
            asyncio.create_task(self.refresh_prompts())
        elif method == "notifications/progress" and self.on_progress:
            self.on_progress(self.name, data.get("params") or {})
        elif method == "notifications/message" and self.on_log:
            self.on_log(self.name, data.get("params") or {})
