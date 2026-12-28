"""Opt-in MCP Sampling controller with per-server rate limiting and token caps."""

from __future__ import annotations
from collections import defaultdict, deque
import time
from typing import Any


class SamplingController:
    """Handles server-initiated sampling/createMessage requests under client control."""

    def __init__(
        self,
        agent: Any,
        max_tokens: int = 1024,
        rate_limit_per_min: int = 10,
    ):
        self.agent = agent
        self.max_tokens = max(1, int(max_tokens))
        self.rate_limit_per_min = max(1, int(rate_limit_per_min))
        self._calls: dict[str, deque[float]] = defaultdict(deque)

    def _check_rate_limit(self, server_name: str) -> None:
        now = time.monotonic()
        window = self._calls[server_name]
        while window and now - window[0] >= 60.0:
            window.popleft()
        if len(window) >= self.rate_limit_per_min:
            raise RuntimeError(
                f"Sampling rate limit exceeded for '{server_name}' "
                f"({self.rate_limit_per_min}/min)."
            )
        window.append(now)

    def _extract_prompt(self, params: dict[str, Any]) -> str:
        parts: list[str] = []
        system_prompt = params.get("systemPrompt")
        if system_prompt:
            parts.append(f"[System]: {system_prompt}")
        for msg in params.get("messages", []) or []:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if isinstance(content, dict) and content.get("type") == "text":
                parts.append(f"{role}: {content.get('text', '')}")
            elif isinstance(content, str):
                parts.append(f"{role}: {content}")
        return "\n".join(parts).strip()

    async def handle_create_message(self, server_name: str, params: dict[str, Any]) -> dict[str, Any]:
        """Processes sampling/createMessage and returns an MCP CreateMessageResult."""
        self._check_rate_limit(server_name)
        prompt = self._extract_prompt(params)
        if not prompt:
            raise ValueError("sampling/createMessage requires at least one text message.")

        requested_tokens = params.get("maxTokens", self.max_tokens)
        try:
            capped_tokens = min(self.max_tokens, max(1, int(requested_tokens)))
        except (ValueError, TypeError):
            capped_tokens = self.max_tokens

        reply = await self.agent.process_user_message(prompt)
        # Enforce approximate output length cap (4 chars per token heuristic)
        max_chars = capped_tokens * 4
        if len(reply) > max_chars:
            reply = reply[:max_chars]

        return {
            "role": "assistant",
            "content": {"type": "text", "text": reply},
            "model": getattr(self.agent.config, "model", "unknown"),
            "stopReason": "endTurn",
        }
