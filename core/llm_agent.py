"""LLM AI Agent with async streaming and autonomous Model Context Protocol (MCP) tool calling."""

from __future__ import annotations
import asyncio
import json
import os
import re
from typing import Any, Awaitable, Callable

import httpx

from config.loader import LLMConfig
from core.server_manager import MCPServerManager

_DEFAULT_KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class AIToolAgent:
    """Orchestrates conversations with LLMs and executes tool calls via the MCP Server Manager."""

    def __init__(
        self,
        config: LLMConfig,
        server_manager: MCPServerManager,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.config = config
        self.server_manager = server_manager
        self.conversation_history: list[dict[str, Any]] = []
        self._external_client = http_client is not None
        self._http_client: httpx.AsyncClient | None = http_client

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
        return self._http_client

    async def close(self) -> None:
        """Closes the underlying async HTTP client if owned by this agent."""
        if self._http_client is not None and not self._external_client:
            try:
                await self._http_client.aclose()
            except Exception:
                pass
            self._http_client = None

    def resolve_api_key(self) -> str:
        """Resolves API key from config, configured env var, or provider default env var."""
        if self.config.api_key:
            return self.config.api_key
        env_name = getattr(self.config, "api_key_env", "") or ""
        if env_name:
            return os.environ.get(env_name, "")
        default_env = _DEFAULT_KEY_ENV.get((self.config.provider or "").lower(), "")
        return os.environ.get(default_env, "") if default_env else ""

    def get_api_key_source(self) -> str:
        """Returns a non-secret label describing where the API key is resolved from."""
        if self.config.api_key:
            return "config (set)"
        env_name = getattr(self.config, "api_key_env", "") or ""
        if env_name:
            return f"env:{env_name} ({'set' if os.environ.get(env_name) else 'unset'})"
        default_env = _DEFAULT_KEY_ENV.get((self.config.provider or "").lower(), "")
        if default_env:
            return f"env:{default_env} ({'set' if os.environ.get(default_env) else 'unset'})"
        return "not required"

    def _prune_history(self) -> None:
        """Caps conversation history length without leaving orphaned leading tool messages."""
        limit = int(getattr(self.config, "max_history_messages", 40) or 0)
        if limit <= 0 or len(self.conversation_history) <= limit:
            return
        trimmed = self.conversation_history[-limit:]
        while trimmed and trimmed[0].get("role") == "tool":
            trimmed.pop(0)
        self.conversation_history = trimmed

    def _build_messages(self) -> list[dict[str, Any]]:
        """Prepends configured system_prompt to the current conversation history."""
        system_prompt = (getattr(self.config, "system_prompt", "") or "").strip()
        if system_prompt:
            return [{"role": "system", "content": system_prompt}, *self.conversation_history]
        return list(self.conversation_history)

    def _rollback_history(self, checkpoint: int) -> None:
        """Restores conversation history to a pre-turn checkpoint on request failure."""
        del self.conversation_history[checkpoint:]

    def _iter_normalized_tools(self) -> list[tuple[str, str, dict[str, Any]]]:
        """Returns connected MCP tools as (name, description, json_schema) tuples."""
        result: list[tuple[str, str, dict[str, Any]]] = []
        for t in self.server_manager.get_all_tools():
            name = t.get("name", "")
            if not name:
                continue
            desc = t.get("description", "")
            if t.get("_has_collision") and t.get("_qualified_name"):
                srv = t.get("_server", "")
                name = t["_qualified_name"]
                if srv:
                    desc = f"[Server: {srv}] {desc}".strip()
            schema = t.get("inputSchema", {})
            if not isinstance(schema, dict) or "type" not in schema:
                schema = {"type": "object", "properties": {}}
            result.append((name, desc, schema))
        return result

    def format_tools_schema(self) -> list[dict[str, Any]]:
        """Converts connected MCP tools to standard OpenAI/Ollama function calling schema."""
        return [
            {"type": "function", "function": {"name": name, "description": desc, "parameters": schema}}
            for name, desc, schema in self._iter_normalized_tools()
        ]

    def format_anthropic_tools_schema(self) -> list[dict[str, Any]]:
        """Converts connected MCP tools to Anthropic Messages API tool schema."""
        return [
            {"name": name, "description": desc, "input_schema": schema}
            for name, desc, schema in self._iter_normalized_tools()
        ]

    def _format_http_error(self, label: str, endpoint: str, exc: Exception) -> str:
        """Formats provider HTTP/network exceptions into readable plain-text errors."""
        if isinstance(exc, httpx.ConnectError):
            hint = "\nEnsure Ollama is running (`ollama serve`) or switch provider in settings.yaml." if label == "Ollama" else ""
            return f"{label} Unreachable: Could not connect to {endpoint} ({exc}).{hint}"
        if isinstance(exc, httpx.TimeoutException):
            return f"{label} Timeout: Request timed out ({exc})."
        if isinstance(exc, httpx.HTTPStatusError):
            return f"{label} HTTP Error ({exc.response.status_code}): {exc.response.text}"
        return f"{label} Error: {exc}"

    async def _with_retries(
        self,
        coro_factory: Callable[[], Awaitable[dict[str, Any]]],
        max_retries: int | None = None,
        base_delay: float = 0.25,
    ) -> dict[str, Any]:
        """Retries transient HTTP/network failures with exponential backoff."""
        retries = max(0, int(getattr(self.config, "max_retries", 2) if max_retries is None else max_retries))
        for attempt in range(retries + 1):
            try:
                return await coro_factory()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in _RETRYABLE_STATUS_CODES or attempt >= retries:
                    raise
            except (httpx.ConnectError, httpx.TimeoutException):
                if attempt >= retries:
                    raise
            await asyncio.sleep(base_delay * (2 ** attempt))
        raise RuntimeError("Retry loop exited unexpectedly")

    def _cap_tool_output(self, text: str) -> str:
        """Truncates oversized tool results to protect the LLM context window."""
        limit = int(getattr(self.config, "max_tool_output_chars", 16000) or 0)
        if limit > 0 and len(text) > limit:
            omitted = len(text) - limit
            return f"{text[:limit]}\n... [truncated {omitted} chars]"
        return text

    def _needs_approval(self, name: str) -> bool:
        """Returns True if invoking the given tool requires explicit user approval."""
        if getattr(self.config, "require_tool_approval", False):
            return True
        protected = set(getattr(self.config, "protected_tools", []) or [])
        if name in protected:
            return True
        match = self.server_manager.find_tool(name)
        if match:
            _, tool = match
            if tool.get("name") in protected:
                return True
            annotations = tool.get("annotations")
            if isinstance(annotations, dict) and annotations.get("destructiveHint") is True:
                return True
        return False

    async def _execute_tool_call(
        self,
        name: str,
        raw_args: Any,
        step: int,
        max_iters: int,
        on_status: Callable[[str], None] | None = None,
        on_approve: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> str:
        """Parses tool arguments, enforces HITL approval gates, invokes the tool, and caps output."""
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
                if not isinstance(args, dict):
                    return f"Tool '{name}' arguments must be a JSON object, got {type(args).__name__}."
            except (json.JSONDecodeError, TypeError) as e:
                return f"Invalid JSON arguments for tool '{name}': {e}"
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}

        if self._needs_approval(name):
            if on_approve is None:
                return f"Tool execution denied: approval required for '{name}'."
            approved = await on_approve(name, args)
            if not approved:
                return f"Tool execution denied by user for '{name}'."

        if on_status:
            on_status(f"[step {step}/{max_iters}] Executing MCP tool '{name}' with arguments: {args}...")

        try:
            result = await self.server_manager.call_tool(name, args)
            return self._cap_tool_output(self._extract_tool_text(result))
        except Exception as e:
            return f"Tool execution failed: {e}"

    async def process_user_message(
        self,
        user_text: str,
        on_status: Callable[[str], None] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        on_approve: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> str:
        """Processes a user input message, handling model communication, streaming, and tool executions."""
        checkpoint = len(self.conversation_history)
        self.conversation_history.append({"role": "user", "content": user_text})
        self._prune_history()
        checkpoint = min(checkpoint, len(self.conversation_history) - 1)

        provider = (self.config.provider or "mock").lower()
        if provider == "mock":
            return await self._handle_mock(user_text, on_status, on_chunk)
        if provider == "ollama":
            return await self._handle_ollama(checkpoint, on_status, on_chunk, on_approve)
        if provider == "openai":
            return await self._handle_openai(checkpoint, on_status, on_chunk, on_approve)
        if provider == "anthropic":
            return await self._handle_anthropic(checkpoint, on_status, on_chunk, on_approve)

        self._rollback_history(checkpoint)
        return f"Unsupported LLM provider: '{provider}'. Supported: ollama, openai, anthropic, mock."

    async def _handle_mock(
        self,
        user_text: str,
        on_status: Callable[[str], None] | None = None,
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Built-in mock provider for offline demonstration and testing."""
        lower = user_text.lower()
        math_match = re.search(r"(\d+[\s\+\-\*\/\%\^]+\d+[\d\s\+\-\*\/\%\^]*)", user_text)

        if math_match or any(w in lower for w in ("math", "calculate", "compute", "evaluate")):
            expr = math_match.group(1).strip() if math_match else "42 * 2"
            if on_status:
                on_status(f"Executing MCP tool 'math_eval' with expression: '{expr}'...")
            try:
                ans = self._extract_tool_text(await self.server_manager.call_tool("math_eval", {"expression": expr}))
                reply = f"According to the MCP math_eval tool, the result is: {ans}"
            except Exception as e:
                reply = f"Attempted to evaluate '{expr}' via MCP, but encountered: {e}"
        elif any(w in lower for w in ("system", "os", "platform", "specs", "version", "environment")):
            if on_status:
                on_status("Executing MCP tool 'system_info'...")
            try:
                info = self._extract_tool_text(await self.server_manager.call_tool("system_info", {}))
                reply = f"Here is the system information from MCP:\n{info}"
            except Exception as e:
                reply = f"Attempted to retrieve system info via MCP, but encountered: {e}"
        elif lower.startswith("echo ") or "echo" in lower:
            msg = user_text[5:].strip() if lower.startswith("echo ") else user_text
            if on_status:
                on_status("Executing MCP tool 'echo'...")
            try:
                echoed = self._extract_tool_text(await self.server_manager.call_tool("echo", {"message": msg}))
                reply = f"MCP Echo returned: {echoed}"
            except Exception as e:
                reply = f"Attempted echo via MCP, but encountered: {e}"
        else:
            tool_names = [t.get("name") for t in self.server_manager.get_all_tools() if t.get("name")]
            reply = (
                f"I am your MCP AI assistant. Connected tools available: {', '.join(tool_names) if tool_names else 'None'}.\n"
                "Try asking me to calculate an expression or inspect your system info!"
            )

        self.conversation_history.append({"role": "assistant", "content": reply})
        self._prune_history()
        if on_chunk:
            on_chunk(reply)
        return reply

    async def _post_ollama_request(
        self,
        endpoint: str,
        payload: dict[str, Any],
        on_chunk: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Sends an async Ollama chat request, streaming NDJSON when on_chunk is set."""
        client = self._get_client()
        if not on_chunk:
            resp = await client.post(endpoint, json=dict(payload, stream=False))
            resp.raise_for_status()
            return resp.json().get("message", {})

        content_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        async with client.stream("POST", endpoint, json=dict(payload, stream=True)) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = chunk.get("message", {})
                if msg.get("content"):
                    content_parts.append(msg["content"])
                    on_chunk(msg["content"])
                if msg.get("tool_calls"):
                    tool_calls.extend(msg["tool_calls"])

        result_msg: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
        if tool_calls:
            result_msg["tool_calls"] = tool_calls
        return result_msg

    async def _handle_ollama(
        self,
        checkpoint: int,
        on_status: Callable[[str], None] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        on_approve: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> str:
        """Executes a bounded multi-step tool-calling loop with a local Ollama instance."""
        endpoint = f"{self.config.base_url.rstrip('/')}/api/chat"
        tools = self.format_tools_schema()
        max_iters = max(1, int(getattr(self.config, "max_tool_iterations", 8)))
        temperature = getattr(self.config, "temperature", 0.7)

        for iteration in range(max_iters):
            payload: dict[str, Any] = {
                "model": self.config.model,
                "messages": self._build_messages(),
                "options": {"temperature": temperature},
            }
            if tools:
                payload["tools"] = tools

            try:
                msg = await self._with_retries(lambda p=payload: self._post_ollama_request(endpoint, p, on_chunk=on_chunk))
            except Exception as e:
                self._rollback_history(checkpoint)
                return self._format_http_error("Ollama", endpoint, e)

            tool_calls = msg.get("tool_calls", [])
            if not tool_calls:
                content = msg.get("content", "(No content returned)")
                self.conversation_history.append({"role": "assistant", "content": content})
                self._prune_history()
                return content

            self.conversation_history.append(msg)
            for call in tool_calls:
                func = call.get("function", {})
                name = func.get("name", "")
                tool_output = await self._execute_tool_call(name, func.get("arguments", {}), iteration + 1, max_iters, on_status, on_approve)
                self.conversation_history.append({"role": "tool", "tool_name": name, "content": tool_output})

        try:
            final_msg = await self._post_ollama_request(
                endpoint,
                {"model": self.config.model, "messages": self._build_messages(), "options": {"temperature": temperature}},
                on_chunk=on_chunk,
            )
            final_content = final_msg.get("content", "(Synthesis complete)")
            self.conversation_history.append({"role": "assistant", "content": final_content})
            self._prune_history()
            return final_content
        except Exception as e:
            self._rollback_history(checkpoint)
            return f"Tool loop reached max iterations ({max_iters}) and synthesis failed: {e}"

    async def _post_openai_request(
        self,
        endpoint: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        on_chunk: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Sends an async OpenAI-compatible chat request, streaming SSE when on_chunk is set."""
        client = self._get_client()
        if not on_chunk:
            resp = await client.post(endpoint, json=dict(payload, stream=False), headers=headers)
            resp.raise_for_status()
            choices = resp.json().get("choices", [])
            return choices[0].get("message", {}) if choices else {}

        content_parts: list[str] = []
        tc_by_index: dict[int, dict[str, Any]] = {}
        async with client.stream("POST", endpoint, json=dict(payload, stream=True), headers=headers) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                try:
                    chunk = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                choices = chunk.get("choices", [])
                if not choices:
                    continue
                delta = choices[0].get("delta", {})
                if delta.get("content"):
                    content_parts.append(delta["content"])
                    on_chunk(delta["content"])
                for tc_delta in delta.get("tool_calls", []) or []:
                    idx = tc_delta.get("index", 0)
                    entry = tc_by_index.setdefault(
                        idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc_delta.get("id"):
                        entry["id"] = tc_delta["id"]
                    if tc_delta.get("type"):
                        entry["type"] = tc_delta["type"]
                    fn = tc_delta.get("function", {})
                    entry["function"]["name"] += fn.get("name", "")
                    entry["function"]["arguments"] += fn.get("arguments", "")

        message: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
        if tc_by_index:
            message["tool_calls"] = [tc_by_index[k] for k in sorted(tc_by_index)]
        return message

    async def _handle_openai(
        self,
        checkpoint: int,
        on_status: Callable[[str], None] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        on_approve: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> str:
        """Executes a bounded multi-step tool-calling loop with an OpenAI-compatible endpoint."""
        endpoint = f"{self.config.base_url.rstrip('/')}/v1/chat/completions"
        tools = self.format_tools_schema()
        max_iters = max(1, int(getattr(self.config, "max_tool_iterations", 8)))
        temperature = getattr(self.config, "temperature", 0.7)
        api_key = self.resolve_api_key()
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

        for iteration in range(max_iters):
            payload: dict[str, Any] = {
                "model": self.config.model,
                "messages": self._build_messages(),
                "temperature": temperature,
            }
            if tools:
                payload["tools"] = tools

            try:
                message = await self._with_retries(lambda p=payload: self._post_openai_request(endpoint, p, headers, on_chunk=on_chunk))
            except Exception as e:
                self._rollback_history(checkpoint)
                return self._format_http_error("API", endpoint, e)

            if not message:
                self._rollback_history(checkpoint)
                return "No response choices returned by model."

            tool_calls = message.get("tool_calls", [])
            if not tool_calls:
                content = message.get("content", "")
                self.conversation_history.append({"role": "assistant", "content": content})
                self._prune_history()
                return content

            self.conversation_history.append(message)
            for call in tool_calls:
                call_id = call.get("id", "call_1")
                func = call.get("function", {})
                tool_output = await self._execute_tool_call(
                    func.get("name", ""), func.get("arguments", "{}"), iteration + 1, max_iters, on_status, on_approve
                )
                self.conversation_history.append({"role": "tool", "tool_call_id": call_id, "content": tool_output})

        try:
            final_message = await self._post_openai_request(
                endpoint,
                {"model": self.config.model, "messages": self._build_messages(), "temperature": temperature},
                headers,
                on_chunk=on_chunk,
            )
            final_content = final_message.get("content", "") if final_message else ""
            self.conversation_history.append({"role": "assistant", "content": final_content})
            self._prune_history()
            return final_content
        except Exception as e:
            self._rollback_history(checkpoint)
            return f"Tool loop reached max iterations ({max_iters}) and synthesis failed: {e}"

    def _to_anthropic_messages(self) -> list[dict[str, Any]]:
        """Translates internal OpenAI-style history to Anthropic Messages API format."""
        messages: list[dict[str, Any]] = []
        for msg in self.conversation_history:
            role = msg.get("role", "user")
            if role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": msg.get("tool_call_id", "call_1"),
                    "content": str(msg.get("content", "")),
                }
                if messages and messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
                    messages[-1]["content"].append(block)
                else:
                    messages.append({"role": "user", "content": [block]})
            elif role == "assistant" and msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if msg.get("content"):
                    blocks.append({"type": "text", "text": str(msg["content"])})
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    raw_args = fn.get("arguments", {})
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
                    except json.JSONDecodeError:
                        parsed_args = {}
                    blocks.append({"type": "tool_use", "id": tc.get("id", "call_1"), "name": fn.get("name", ""), "input": parsed_args})
                messages.append({"role": "assistant", "content": blocks})
            else:
                messages.append({"role": "assistant" if role == "assistant" else "user", "content": str(msg.get("content", ""))})
        return messages

    async def _post_anthropic_request(
        self,
        endpoint: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        on_chunk: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Sends an async Anthropic Messages API request, streaming SSE when on_chunk is set."""
        client = self._get_client()
        if not on_chunk:
            resp = await client.post(endpoint, json=dict(payload, stream=False), headers=headers)
            resp.raise_for_status()
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for block in resp.json().get("content", []) or []:
                if block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
                elif block.get("type") == "tool_use":
                    tool_calls.append({
                        "id": block.get("id", "call_1"),
                        "type": "function",
                        "function": {"name": block.get("name", ""), "arguments": block.get("input", {})},
                    })
            msg: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts)}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            return msg

        text_parts = []
        blocks_by_idx: dict[int, dict[str, Any]] = {}
        async with client.stream("POST", endpoint, json=dict(payload, stream=True), headers=headers) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                etype = event.get("type")
                if etype == "content_block_start":
                    cb = event.get("content_block", {})
                    if cb.get("type") == "tool_use":
                        blocks_by_idx[event.get("index", 0)] = {
                            "id": cb.get("id", "call_1"),
                            "name": cb.get("name", ""),
                            "input_json": "",
                        }
                elif etype == "content_block_delta":
                    idx = event.get("index", 0)
                    delta = event.get("delta", {})
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        text_parts.append(delta["text"])
                        on_chunk(delta["text"])
                    elif delta.get("type") == "input_json_delta" and idx in blocks_by_idx:
                        blocks_by_idx[idx]["input_json"] += delta.get("partial_json", "")
                elif etype == "message_stop":
                    break

        tool_calls = []
        for idx in sorted(blocks_by_idx):
            b = blocks_by_idx[idx]
            raw_json = b["input_json"] or "{}"
            try:
                parsed_input: Any = json.loads(raw_json)
            except json.JSONDecodeError:
                parsed_input = raw_json
            tool_calls.append({"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": parsed_input}})

        result_msg: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts)}
        if tool_calls:
            result_msg["tool_calls"] = tool_calls
        return result_msg

    async def _handle_anthropic(
        self,
        checkpoint: int,
        on_status: Callable[[str], None] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        on_approve: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> str:
        """Executes a bounded multi-step tool-calling loop with Anthropic's Messages API."""
        base_url = (self.config.base_url or "").strip()
        if not base_url or base_url.rstrip("/") == "http://localhost:11434":
            base_url = "https://api.anthropic.com"
        endpoint = f"{base_url.rstrip('/')}/v1/messages"

        api_key = self.resolve_api_key()
        headers = {"anthropic-version": "2023-06-01", "Content-Type": "application/json"}
        if api_key:
            headers["x-api-key"] = api_key

        tools = self.format_anthropic_tools_schema()
        max_iters = max(1, int(getattr(self.config, "max_tool_iterations", 8)))
        temperature = getattr(self.config, "temperature", 0.7)
        system_prompt = (getattr(self.config, "system_prompt", "") or "").strip()

        for iteration in range(max_iters):
            payload: dict[str, Any] = {
                "model": self.config.model,
                "max_tokens": 4096,
                "temperature": temperature,
                "messages": self._to_anthropic_messages(),
            }
            if system_prompt:
                payload["system"] = system_prompt
            if tools:
                payload["tools"] = tools

            try:
                message = await self._with_retries(lambda p=payload: self._post_anthropic_request(endpoint, p, headers, on_chunk=on_chunk))
            except Exception as e:
                self._rollback_history(checkpoint)
                return self._format_http_error("Anthropic", endpoint, e)

            tool_calls = message.get("tool_calls", [])
            if not tool_calls:
                content = message.get("content", "")
                self.conversation_history.append({"role": "assistant", "content": content})
                self._prune_history()
                return content

            self.conversation_history.append(message)
            for call in tool_calls:
                fn = call.get("function", {})
                tool_output = await self._execute_tool_call(
                    fn.get("name", ""), fn.get("arguments", {}), iteration + 1, max_iters, on_status, on_approve
                )
                self.conversation_history.append({"role": "tool", "tool_call_id": call.get("id", "call_1"), "content": tool_output})

        final_payload: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": 4096,
            "temperature": temperature,
            "messages": self._to_anthropic_messages(),
        }
        if system_prompt:
            final_payload["system"] = system_prompt
        try:
            final_message = await self._post_anthropic_request(endpoint, final_payload, headers, on_chunk=on_chunk)
            final_content = final_message.get("content", "")
            self.conversation_history.append({"role": "assistant", "content": final_content})
            self._prune_history()
            return final_content
        except Exception as e:
            self._rollback_history(checkpoint)
            return f"Tool loop reached max iterations ({max_iters}) and synthesis failed: {e}"

    def _extract_tool_text(self, tool_result: dict[str, Any]) -> str:
        """Extracts human-readable text from standard MCP tool call results."""
        if not isinstance(tool_result, dict):
            return str(tool_result)
        is_error = bool(tool_result.get("isError", False))
        texts = []
        for item in tool_result.get("content", []):
            if not isinstance(item, dict):
                texts.append(str(item))
                continue
            item_type = item.get("type")
            if item_type == "text":
                texts.append(item.get("text", ""))
            elif item_type == "image":
                texts.append(f"[Image: {item.get('mimeType', 'image/unknown')}, {len(item.get('data', ''))} base64 chars]")
            elif item_type == "resource":
                res = item.get("resource", {}) if isinstance(item.get("resource"), dict) else {}
                uri = res.get("uri", "")
                if "text" in res:
                    texts.append(f"[Resource: {uri}]\n{res['text']}")
                elif "blob" in res:
                    texts.append(f"[Resource: {uri} ({res.get('mimeType', 'application/octet-stream')}), {len(str(res['blob']))} base64 chars]")
                else:
                    texts.append(f"[Resource: {uri}]")
            else:
                texts.append(str(item))
        body = "\n".join(texts) if texts else json.dumps(tool_result)
        return f"[Tool Error] {body}" if is_error else body
