# Development & Testing

## Setup

```bash
pip install -e ".[dev]"
```

Requires **Python 3.11+**. Runtime dependencies are defined in `pyproject.toml` and `requirements.txt`:
- `textual>=3.0,<4`
- `pyyaml>=6.0,<7`
- `httpx>=0.27,<1`

Optional dev dependency:
- `pytest>=8.0`

## Running Tests

```bash
pytest -v
```

Test suite overview:
- `tests/test_config_and_features.py` — config defaults, invalid YAML fallback, remote/legacy config keys, macro backslash safety, notifications, and triggers.
- `tests/test_mcp_client_and_server.py` — `sample_server.py` math bounds and `prompts/get`, >64 KiB stdout payloads, `stderr` buffering, crash failure propagation, cursor pagination, server `ping`, `tools/list_changed`, Streamable HTTP transport (`httpx.MockTransport`), and multi-server tool collision disambiguation.
- `tests/test_llm_agent.py` — Ollama NDJSON streaming, OpenAI SSE streaming (chunked `tool_calls`), Anthropic Claude SSE streaming, `temperature`, `system_prompt`, Ollama `tool_name`, JSON parse-error recovery, history rollback/pruning, env-var API keys, and `_extract_tool_text()`.
- `tests/test_tui_and_commands.py` — dynamic theme resolution, telemetry subtitle/status bar, `COMMAND_REGISTRY` autocomplete sync, interactive `Tree` sidebar prefill, Rich markup escaping/fallback, Markdown rendering, non-blocking worker + `/cancel`, and `/quit` subprocess cleanup.

## Bundled Sample Server

`assets/sample_server.py` is a standalone MCP 2024-11-05 stdio server included for zero-setup testing:
- **Tools:** `echo`, `system_info`, `math_eval` (safe AST evaluator with length, node count, boolean, and exponentiation bounds)
- **Resource:** `memo://welcome`
- **Prompt:** `system_check` (supports both `prompts/list` and `prompts/get`)

## Conventions

- Keep every Python file focused and under **800 lines**.
- Escape all untrusted/dynamic text before interpolating into Rich markup (`rich.markup.escape`).
- Run `pytest -v` before opening a pull request.
