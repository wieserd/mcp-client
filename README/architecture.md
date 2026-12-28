# Architecture

`mcp-client` is organized into focused, modular layers (every Python module is kept under 800 lines).

## Layers & Module Map

```text
main.py                    Entry point (loads config and launches MCPApp)
config/
  loader.py                Dataclass schema + YAML loader with defaults/fallbacks
  settings.yaml            Default MCP servers, LLM, UI, macro, and logging config
core/
  mcp_transport.py         MCPTransport ABC + Stdio, Streamable HTTP, and SSE transports
  mcp_client.py            MCPClientSession (JSON-RPC 2.0, pagination, ping, list_changed)
  server_manager.py        Multi-server lifecycle, routing, and tool collision disambiguation
  llm_agent.py             Async streaming AIToolAgent (Ollama, OpenAI, Anthropic, Mock)
  commands.py              COMMAND_REGISTRY and process_command() dispatcher
  command_utils.py         Shared emit(), refresh_sidebar(), LineStreamWriter, run_ai_prompt()
  commands_mcp.py          /servers, /sidebar, /tools, /call, /resources, /read, /prompts
  commands_llm.py          /ai, /llm
  commands_utility.py      /quit, /cancel, /help, /log, /macro, /notify, /trigger, /ticker, /status, /search, /clear
features/
  chat_logger.py           Daily file logger (logs/session_YYYY-MM-DD.log)
  macros.py                Macro expansion ($1, $*, ;) with safe backslash handling
  notifications.py         Keyword watch alerts and optional bell sound
  scripting.py             Regex triggers and recurring timed tickers
ui/
  interface.py             MCPApp (Textual App, @work background commands, dynamic themes)
  server_sidebar.py        Interactive Textual Tree MCP Explorer sidebar
  output_renderer.py       RichLog writer with MarkupError fallback, Markdown, and incoming hooks
  input_handler.py         HistoryInput with command history and COMMAND_REGISTRY Tab completion
  search_box.py            Collapsible scrollback search drawer
  status_bar.py            Live MCP, LLM, logger, alert, automation, and clock bar
assets/
  sample_server.py         Bundled standalone MCP 2024-11-05 stdio server
  themes/default.css       Default Textual theme stylesheet
  logo.txt                 Startup ASCII banner
```

## Key Design Decisions

### MCP Multi-Server Engine
- **Transports:** `StdioMCPTransport` (16 MiB `StreamReader` limit, 200-line `stderr` ring buffer, clean terminate/kill/reap shutdown), `StreamableHTTPMCPTransport` (JSON + SSE responses, `Mcp-Session-Id` propagation, `${ENV_VAR}` header expansion), and `SSEMCPTransport`.
- **Failure Handling:** EOF, subprocess crash, or stream overrun immediately marks the session `"error"`, captures trailing `stderr`, and fails all pending request futures instead of waiting for timeouts.
- **Spec Compliance:** Follows `nextCursor` pagination on `tools/list`, `resources/list`, and `prompts/list`; responds to server-initiated `ping` (and returns `-32601` for unsupported requests); refreshes capabilities automatically on `notifications/*/list_changed`.
- **Tool Disambiguation:** Unambiguous tool names work directly. If multiple connected servers expose the same tool name, `MCPServerManager` qualifies them as `server__tool` (and also accepts `server:tool`) and raises a `ValueError` on ambiguous unqualified calls.

### Async Streaming LLM Agent
- Uses `httpx.AsyncClient` with NDJSON streaming for **Ollama**, SSE streaming (including fragmented `tool_calls` reassembly) for **OpenAI-compatible** APIs, and native SSE Messages API (`tool_use` / `tool_result`) for **Anthropic Claude**.
- Runs a bounded multi-step tool loop (`llm.max_tool_iterations`, default `8`) keeping `tools` enabled until the model finishes.
- Handles `temperature`, `system_prompt`, `max_history_messages` pruning, history rollback on failed HTTP turns, JSON argument parse-error recovery, and env-var API key resolution.

### Responsive Textual TUI
- Clears `#input_bar` immediately on submit and executes commands/LLM requests inside a `@work(group="commands")` worker so the UI stays responsive and `/cancel` can interrupt active calls.
- Escapes dynamic/untrusted text with `rich.markup.escape`, falls back safely on `MarkupError`, and renders non-streamed AI replies with `rich.markdown.Markdown`.
- Routes incoming MCP tool text and AI replies through `OutputRenderer.run_incoming_hooks()` so notification watches and triggers work seamlessly.
