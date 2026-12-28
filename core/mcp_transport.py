"""Transport layer abstractions for Model Context Protocol (MCP) sessions."""

from __future__ import annotations
from abc import ABC, abstractmethod
import asyncio
from collections import deque
import json
import os
import re
from typing import Any, Awaitable, Callable
from urllib.parse import urljoin

import httpx

DEFAULT_STREAM_LIMIT = 16 * 1024 * 1024  # 16 MiB

MessageCallback = Callable[[dict[str, Any]], Awaitable[None]]
ErrorCallback = Callable[[str], None]

_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def expand_env_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """Expands ${ENV_VAR} placeholders in HTTP header values from the environment."""
    if not headers:
        return {}
    expanded: dict[str, str] = {}
    for k, v in headers.items():
        expanded[str(k)] = _ENV_VAR_PATTERN.sub(
            lambda m: os.environ.get(m.group(1), ""),
            str(v),
        )
    return expanded


def _parse_sse_data_lines(lines: list[str]) -> list[dict[str, Any]]:
    """Extracts JSON-RPC payloads from SSE data lines."""
    messages: list[dict[str, Any]] = []
    data_buf: list[str] = []

    def _flush() -> None:
        if not data_buf:
            return
        raw = "\n".join(data_buf).strip()
        data_buf.clear()
        if not raw or raw == "[DONE]":
            return
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return
        if isinstance(parsed, dict):
            messages.append(parsed)
        elif isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict):
                    messages.append(item)

    for line in lines:
        if not line:
            _flush()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_buf.append(line[5:].lstrip())
    _flush()
    return messages


class MCPTransport(ABC):
    """Abstract transport interface for JSON-RPC 2.0 MCP communication."""

    @abstractmethod
    async def start(
        self,
        on_message: MessageCallback,
        on_error: ErrorCallback,
    ) -> None:
        """Initializes the transport and begins delivering incoming messages."""

    @abstractmethod
    async def send(self, payload: dict[str, Any]) -> None:
        """Sends a JSON-RPC 2.0 message to the server."""

    @abstractmethod
    async def stop(self) -> None:
        """Shuts down the transport and releases resources."""

    @abstractmethod
    def is_running(self) -> bool:
        """Returns True if the transport is ready to send/receive messages."""

    def get_stderr_logs(self, limit: int = 50) -> list[str]:
        """Returns buffered stderr output if supported by the transport."""
        return []


class StdioMCPTransport(MCPTransport):
    """Stdio subprocess transport for local MCP servers."""

    def __init__(
        self,
        name: str,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        stream_limit: int = DEFAULT_STREAM_LIMIT,
    ):
        self.name = name
        self.command = command
        self.args = args or []
        self.env = env or {}
        self.cwd = cwd
        self.stream_limit = stream_limit

        self.process: asyncio.subprocess.Process | None = None
        self.stderr_logs: deque[str] = deque(maxlen=200)
        self._read_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._stopping: bool = False
        self._on_message: MessageCallback | None = None
        self._on_error: ErrorCallback | None = None

    def is_running(self) -> bool:
        return bool(self.process and self.process.stdin and self.process.returncode is None)

    def get_stderr_logs(self, limit: int = 50) -> list[str]:
        if limit <= 0:
            return list(self.stderr_logs)
        return list(self.stderr_logs)[-limit:]

    async def start(self, on_message: MessageCallback, on_error: ErrorCallback) -> None:
        self._on_message = on_message
        self._on_error = on_error
        self._stopping = False
        self.stderr_logs.clear()

        full_env = os.environ.copy()
        full_env.update(self.env)

        self.process = await asyncio.create_subprocess_exec(
            self.command,
            *self.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=full_env,
            cwd=self.cwd,
            limit=self.stream_limit,
        )

        self._read_task = asyncio.create_task(self._listen_stdout())
        self._stderr_task = asyncio.create_task(self._listen_stderr())

    async def send(self, payload: dict[str, Any]) -> None:
        if not self.is_running() or not self.process or not self.process.stdin:
            raise RuntimeError(f"Server '{self.name}' is not running.")
        message_bytes = (json.dumps(payload) + "\n").encode("utf-8")
        self.process.stdin.write(message_bytes)
        await self.process.stdin.drain()

    async def stop(self) -> None:
        self._stopping = True

        current_task = asyncio.current_task()
        for attr in ("_read_task", "_stderr_task"):
            task = getattr(self, attr)
            setattr(self, attr, None)
            if task and not task.done() and task is not current_task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self.process:
            try:
                if self.process.returncode is None:
                    self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except Exception:
                try:
                    self.process.kill()
                    await asyncio.wait_for(self.process.wait(), timeout=2.0)
                except Exception:
                    pass
            self.process = None

    async def _listen_stdout(self) -> None:
        error_msg: str | None = None
        cancelled = False

        while self.process and self.process.stdout and not self.process.stdout.at_eof():
            try:
                line = await self.process.stdout.readline()
                if not line:
                    break
                line_str = line.decode("utf-8", "ignore").strip()
                if not line_str:
                    continue
                try:
                    data = json.loads(line_str)
                except json.JSONDecodeError:
                    continue
                if self._on_message:
                    await self._on_message(data)
            except asyncio.CancelledError:
                cancelled = True
                break
            except Exception as e:
                error_msg = f"MCP stdout reader error for '{self.name}': {e}"
                break

        if not cancelled and not self._stopping:
            if error_msg is None:
                rc = self.process.returncode if self.process else None
                if rc is not None:
                    error_msg = f"MCP server '{self.name}' exited unexpectedly (code={rc})"
                else:
                    error_msg = f"MCP server '{self.name}' closed stdout unexpectedly"
            trailing = self.get_stderr_logs(limit=3)
            if trailing:
                error_msg += f" | stderr: {' ; '.join(trailing)}"
            if self._on_error:
                self._on_error(error_msg)

    async def _listen_stderr(self) -> None:
        while self.process and self.process.stderr and not self.process.stderr.at_eof():
            try:
                line = await self.process.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if text:
                    self.stderr_logs.append(text)
            except asyncio.CancelledError:
                break
            except Exception:
                break


class StreamableHTTPMCPTransport(MCPTransport):
    """Streamable HTTP transport (MCP 2025-03-26 / remote HTTP servers)."""

    def __init__(
        self,
        name: str,
        url: str,
        headers: dict[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
        oauth_manager: Any = None,
    ):
        self.name = name
        self.url = url
        self.headers = expand_env_headers(headers)
        self._external_client = http_client is not None
        self._client = http_client
        self.timeout = timeout
        self.oauth_manager = oauth_manager
        self.session_id: str | None = None
        self._started: bool = False
        self._on_message: MessageCallback | None = None
        self._on_error: ErrorCallback | None = None

    def is_running(self) -> bool:
        return self._started and self._client is not None

    async def start(self, on_message: MessageCallback, on_error: ErrorCallback) -> None:
        if not self.url:
            raise ValueError(f"HTTP MCP server '{self.name}' requires a valid url.")
        self._on_message = on_message
        self._on_error = on_error
        self.session_id = None
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        self._started = True

    async def _request_headers(self) -> dict[str, str]:
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        hdrs.update(self.headers)
        if self.oauth_manager is not None and self._client is not None:
            token = await self.oauth_manager.get_access_token(self._client)
            hdrs["Authorization"] = f"Bearer {token}"
        if self.session_id:
            hdrs["Mcp-Session-Id"] = self.session_id
        return hdrs

    async def send(self, payload: dict[str, Any]) -> None:
        if not self.is_running() or not self._client:
            raise RuntimeError(f"HTTP MCP server '{self.name}' is not running.")

        try:
            headers = await self._request_headers()
            resp = await self._client.post(
                self.url,
                json=payload,
                headers=headers,
            )
            resp.raise_for_status()
        except Exception as e:
            if self._on_error:
                self._on_error(f"HTTP transport error for '{self.name}': {e}")
            raise

        new_session_id = resp.headers.get("mcp-session-id")
        if new_session_id:
            self.session_id = new_session_id

        if resp.status_code == 202 or not resp.content:
            return

        content_type = resp.headers.get("content-type", "").lower()
        if "text/event-stream" in content_type:
            messages = _parse_sse_data_lines(resp.text.splitlines())
            for msg in messages:
                if self._on_message:
                    await self._on_message(msg)
            return

        data = resp.json()
        if isinstance(data, dict):
            if self._on_message:
                await self._on_message(data)
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and self._on_message:
                    await self._on_message(item)

    async def stop(self) -> None:
        self._started = False
        if self._client and not self._external_client:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None


class SSEMCPTransport(MCPTransport):
    """Legacy HTTP+SSE transport (MCP 2024-11-05 remote servers)."""

    def __init__(
        self,
        name: str,
        url: str,
        headers: dict[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ):
        self.name = name
        self.url = url
        self.headers = expand_env_headers(headers)
        self._external_client = http_client is not None
        self._client = http_client
        self.timeout = timeout
        self._post_url: str | None = None
        self._endpoint_ready = asyncio.Event()
        self._listen_task: asyncio.Task | None = None
        self._stopping: bool = False
        self._on_message: MessageCallback | None = None
        self._on_error: ErrorCallback | None = None

    def is_running(self) -> bool:
        return bool(self._client and self._post_url and not self._stopping)

    async def start(self, on_message: MessageCallback, on_error: ErrorCallback) -> None:
        if not self.url:
            raise ValueError(f"SSE MCP server '{self.name}' requires a valid url.")
        self._on_message = on_message
        self._on_error = on_error
        self._stopping = False
        self._post_url = None
        self._endpoint_ready = asyncio.Event()

        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, read=None))

        self._listen_task = asyncio.create_task(self._listen_sse())
        await asyncio.wait_for(self._endpoint_ready.wait(), timeout=15.0)
        if not self._post_url:
            raise RuntimeError(f"SSE MCP server '{self.name}' did not send an endpoint event.")

    async def _listen_sse(self) -> None:
        error_msg: str | None = None
        cancelled = False
        event_type = "message"
        data_lines: list[str] = []

        async def _dispatch_event() -> None:
            nonlocal event_type
            raw = "\n".join(data_lines).strip()
            data_lines.clear()
            ev = event_type
            event_type = "message"
            if not raw:
                return
            if ev == "endpoint":
                self._post_url = urljoin(self.url, raw)
                self._endpoint_ready.set()
            elif ev == "message":
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    return
                if isinstance(parsed, dict) and self._on_message:
                    await self._on_message(parsed)

        try:
            hdrs = {"Accept": "text/event-stream"}
            hdrs.update(self.headers)
            assert self._client is not None
            async with self._client.stream("GET", self.url, headers=hdrs) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        await _dispatch_event()
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        event_type = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                await _dispatch_event()
        except asyncio.CancelledError:
            cancelled = True
        except Exception as e:
            error_msg = f"SSE stream error for '{self.name}': {e}"
        finally:
            self._endpoint_ready.set()

        if not cancelled and not self._stopping:
            if error_msg is None:
                error_msg = f"SSE stream closed unexpectedly for '{self.name}'"
            if self._on_error:
                self._on_error(error_msg)

    async def send(self, payload: dict[str, Any]) -> None:
        if not self.is_running() or not self._client or not self._post_url:
            raise RuntimeError(f"SSE MCP server '{self.name}' is not running.")
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(self.headers)
        resp = await self._client.post(self._post_url, json=payload, headers=hdrs)
        resp.raise_for_status()

    async def stop(self) -> None:
        self._stopping = True
        current_task = asyncio.current_task()
        task = self._listen_task
        self._listen_task = None
        if task and not task.done() and task is not current_task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._client and not self._external_client:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        self._post_url = None
