# Configuration Reference

Application settings live in `config/settings.yaml` (parsed by `config/loader.py`). Missing or invalid files fall back safely to built-in defaults.

## Full Example

```yaml
mcpServers:
  # Local stdio subprocess (bundled demo server)
  sample:
    command: "python3"
    args: ["-u", "assets/sample_server.py"]

  # Remote Streamable HTTP server
  # remote_http:
  #   transport: "http"
  #   url: "https://example.com/mcp"
  #   headers:
  #     Authorization: "Bearer ${MCP_API_TOKEN}"

  # Remote HTTP+SSE server
  # remote_sse:
  #   transport: "sse"
  #   url: "https://example.com/sse"

llm:
  enabled: true
  provider: "mock"             # ollama, openai, anthropic, mock
  base_url: "http://localhost:11434"
  model: "llama3.2"
  api_key: ""                  # optional; prefer env vars below
  api_key_env: ""              # optional custom env var name
  system_prompt: ""
  temperature: 0.7
  max_tool_iterations: 8
  max_history_messages: 40

ui:
  theme: "default"             # resolves assets/themes/<theme>.css
  show_sidebar: true           # falls back to legacy show_user_list if set
  show_status_bar: true

macros:
  sysinfo: "/call system_info {}"

logging:
  enabled: true
  path: "logs"
  level: "full"                # chat, system, or full
```

## Notes

### API Key Resolution Order
1. `llm.api_key` in `config/settings.yaml` (if non-empty)
2. Environment variable named in `llm.api_key_env` (if set)
3. Provider default environment variable:
   - `openai` → `OPENAI_API_KEY`
   - `anthropic` → `ANTHROPIC_API_KEY`

When `provider` is `anthropic` and `base_url` is empty or still `http://localhost:11434`, the client automatically defaults to `https://api.anthropic.com`.

### Remote MCP Server Headers
Header values support `${ENV_VAR}` expansion from the process environment (for example, `Authorization: "Bearer ${MCP_API_TOKEN}"`).

### Themes
Set `ui.theme` to match a `.css` file inside `assets/themes/`. Unknown names or path-traversal values safely fall back to `assets/themes/default.css`.
