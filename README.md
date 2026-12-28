# MCP Client

A pure-Python, Textual-based terminal client for **Anthropic's Model Context Protocol (MCP)** with a streaming, multi-step tool-calling AI assistant.

## Highlights

- **Multi-server MCP engine** — stdio subprocess, Streamable HTTP, and SSE transports with 16 MiB buffers, `stderr` logs, pagination, `ping`/`list_changed`, and tool collision disambiguation.
- **Async streaming LLM agent** — Ollama, OpenAI-compatible, Anthropic Claude, and offline Mock demo with bounded multi-step tool loops and env-var API keys.
- **Interactive Textual TUI** — `Tree` MCP Explorer sidebar, background workers with `/cancel`, Markdown replies, safe markup escaping, scrollback search, and `Tab` autocomplete synced with `COMMAND_REGISTRY`.

## Quick Start

```bash
pip install -e ".[dev]"
python3 main.py
```

Run tests:

```bash
pytest -v
```

## Documentation

- [Architecture & Module Map](README/architecture.md) — system layers, transports, LLM agent, and TUI design
- [Commands & Keybindings](README/commands.md) — slash commands, shortcuts, and sidebar actions
- [Configuration Reference](README/configuration.md) — `config/settings.yaml`, env-var API keys, and themes
- [Development & Testing](README/development.md) — dev setup, `pytest` suite, sample server, and conventions

## License

MIT — see [LICENSE](LICENSE).
