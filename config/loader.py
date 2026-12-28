"""Configuration loader and schema definitions for the MCP client."""

from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import yaml


class _DictAccessMixin:
    """Provides read-only dict-style .get() and [] access on config dataclasses."""

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)


@dataclass
class UIConfig(_DictAccessMixin):
    """User interface configuration."""
    theme: str = "default"
    show_sidebar: bool = True
    show_status_bar: bool = True


@dataclass
class LoggingConfig(_DictAccessMixin):
    """Chat and session logging configuration."""
    enabled: bool = True
    path: str = "logs"
    level: str = "full"


@dataclass
class MCPServerDefinition(_DictAccessMixin):
    """Configuration definition for an AI Model Context Protocol server."""
    command: str = "python3"
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    transport: str = "stdio"  # stdio, http (streamable_http), or sse
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    oauth: dict[str, Any] | None = None


@dataclass
class LLMConfig(_DictAccessMixin):
    """Configuration definition for AI language model integration and tool calling."""
    enabled: bool = True
    provider: str = "mock"  # ollama, openai, anthropic, mock
    base_url: str = "http://localhost:11434"
    model: str = "llama3.2"
    api_key: str = ""
    api_key_env: str = ""
    system_prompt: str = ""
    temperature: float = 0.7
    max_tool_iterations: int = 8
    max_history_messages: int = 40
    max_tool_output_chars: int = 16000
    max_retries: int = 2
    require_tool_approval: bool = False
    protected_tools: list[str] = field(default_factory=list)
    sampling_enabled: bool = False
    sampling_max_tokens: int = 1024
    sampling_rate_limit_per_min: int = 10


@dataclass
class AppConfig(_DictAccessMixin):
    """Root configuration model for the application."""
    ui: UIConfig = field(default_factory=UIConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    macros: dict[str, str] = field(default_factory=dict)
    mcp_servers: dict[str, MCPServerDefinition] = field(default_factory=dict)
    llm: LLMConfig = field(default_factory=LLMConfig)
    roots: list[str] = field(default_factory=list)


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def load_config(config_path: Path | str | None = None) -> AppConfig:
    """Loads application configuration from settings.yaml or falls back to defaults."""
    target_path = Path(config_path) if config_path is not None else Path(__file__).parent / "settings.yaml"

    raw_data: dict[str, Any] = {}
    if target_path.is_file():
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                loaded = yaml.safe_load(f)
                if isinstance(loaded, dict):
                    raw_data = loaded
                else:
                    print(f"Warning: {target_path} is not a valid dictionary mapping. Using defaults.")
        except (yaml.YAMLError, OSError) as e:
            print(f"Warning: Error loading {target_path}: {e}. Using defaults.")

    ui_raw = raw_data.get("ui") or {}
    logging_raw = raw_data.get("logging") or {}
    macros_raw = raw_data.get("macros") or {}
    mcp_raw = raw_data.get("mcpServers") or raw_data.get("mcp_servers") or {}
    llm_raw = raw_data.get("llm") or {}

    ui = UIConfig(
        theme=str(ui_raw.get("theme", "default")),
        show_sidebar=bool(ui_raw.get("show_sidebar", ui_raw.get("show_user_list", True))),
        show_status_bar=bool(ui_raw.get("show_status_bar", True)),
    )
    logging_cfg = LoggingConfig(
        enabled=bool(logging_raw.get("enabled", True)),
        path=str(logging_raw.get("path", "logs")),
        level=str(logging_raw.get("level", "full")),
    )
    macros = {str(k): str(v) for k, v in macros_raw.items()} if isinstance(macros_raw, dict) else {}

    mcp_servers: dict[str, MCPServerDefinition] = {}
    if isinstance(mcp_raw, dict):
        for s_name, s_cfg in mcp_raw.items():
            if not isinstance(s_cfg, dict):
                continue
            url = str(s_cfg.get("url", ""))
            mcp_servers[str(s_name)] = MCPServerDefinition(
                command=str(s_cfg.get("command", "python3")),
                args=[str(a) for a in s_cfg.get("args", [])] if isinstance(s_cfg.get("args"), list) else [],
                env={str(k): str(v) for k, v in s_cfg.get("env", {}).items()} if isinstance(s_cfg.get("env"), dict) else {},
                transport=str(s_cfg.get("transport", "http" if url else "stdio")).lower(),
                url=url,
                headers={str(k): str(v) for k, v in s_cfg.get("headers", {}).items()} if isinstance(s_cfg.get("headers"), dict) else {},
                oauth=dict(s_cfg["oauth"]) if isinstance(s_cfg.get("oauth"), dict) else None,
            )

    llm = LLMConfig(
        enabled=bool(llm_raw.get("enabled", True)),
        provider=str(llm_raw.get("provider", "mock")),
        base_url=str(llm_raw.get("base_url", "http://localhost:11434")),
        model=str(llm_raw.get("model", "llama3.2")),
        api_key=str(llm_raw.get("api_key", "")),
        api_key_env=str(llm_raw.get("api_key_env", "")),
        system_prompt=str(llm_raw.get("system_prompt", "")),
        temperature=float(llm_raw.get("temperature", 0.7)),
        max_tool_iterations=max(1, _safe_int(llm_raw.get("max_tool_iterations", 8), 8)),
        max_history_messages=max(2, _safe_int(llm_raw.get("max_history_messages", 40), 40)),
        max_tool_output_chars=max(0, _safe_int(llm_raw.get("max_tool_output_chars", 16000), 16000)),
        max_retries=max(0, _safe_int(llm_raw.get("max_retries", 2), 2)),
        require_tool_approval=bool(llm_raw.get("require_tool_approval", False)),
        protected_tools=[str(t) for t in llm_raw.get("protected_tools", [])] if isinstance(llm_raw.get("protected_tools"), list) else [],
        sampling_enabled=bool(llm_raw.get("sampling_enabled", False)),
        sampling_max_tokens=max(1, _safe_int(llm_raw.get("sampling_max_tokens", 1024), 1024)),
        sampling_rate_limit_per_min=max(1, _safe_int(llm_raw.get("sampling_rate_limit_per_min", 10), 10)),
    )

    roots_raw = raw_data.get("roots")
    roots = [str(r) for r in roots_raw] if isinstance(roots_raw, list) else []

    return AppConfig(
        ui=ui,
        logging=logging_cfg,
        macros=macros,
        mcp_servers=mcp_servers,
        llm=llm,
        roots=roots,
    )
