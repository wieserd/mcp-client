# Commands & Keybindings

## Keyboard Shortcuts

| Key | Action |
|---|---|
| `Tab` | Context-aware autocompletion (commands, subcommands, tools, servers, resources, prompts; press again to cycle) |
| `Up` / `Down` | Cycle through input history |
| `F2` / `Ctrl+B` | Toggle interactive MCP Explorer sidebar |
| `F3` | Toggle bottom telemetry status bar |
| `Ctrl+F` / `F4` | Open / close scrollback search drawer |
| `Esc` | Close search drawer or clear input bar |

## MCP Server, Tool, Resource & Prompt Commands

| Command | Usage | Description |
|---|---|---|
| `/servers` | `/servers [list\|start <n>\|stop <n>\|add <n> <cmd\|url> [args...\|--sse]\|logs <n> [lines]\|toggle]` | Manage local stdio and remote HTTP/SSE MCP servers and inspect buffered `stderr` logs |
| `/tools` | `/tools [tool_name]` | List available tools (qualified on collision) or inspect a tool's parameter schema |
| `/call` | `/call <tool_name> [json_args]` | Execute an MCP tool (`isError`, `text`, `image`, and `resource` blocks) |
| `/resources` | `/resources` | List resources exposed by connected MCP servers |
| `/read` | `/read <uri>` | Read a resource by URI |
| `/prompts` | `/prompts [name] [json_args]` | List prompt templates or fetch a specific prompt |
| `/sidebar` | `/sidebar [toggle\|refresh]` | Toggle or refresh the MCP Explorer sidebar (alias: `/explorer`) |

## AI Assistant & LLM Commands

| Command | Usage | Description |
|---|---|---|
| `/ai` | `/ai <prompt>` | Send a prompt to the AI agent (alias: `/ask`); plain text without `/` also routes here |
| `/llm` | `/llm [status\|toggle\|provider <p>\|model <m>\|clear]` | Inspect status, toggle AI chat, switch provider (`ollama`, `openai`, `anthropic`, `mock`), change model, or clear history |
| `/cancel` | `/cancel` | Cancel running background command/LLM workers |

## General & Automation Commands

| Command | Usage | Description |
|---|---|---|
| `/status` | `/status [bar [toggle\|on\|off]]` | Show MCP servers, LLM, logger, alert, and automation telemetry, or toggle the status bar |
| `/search` | `/search <query>` | Search scrollback history (alias: `/find`) |
| `/macro` | `/macro [list\|set <n> <tmpl>\|del <n>]` | Manage custom macros (`$1`, `$*`, chained `;`) |
| `/log` | `/log [status\|on\|off]` | View or toggle session file logging |
| `/notify` | `/notify [status\|on\|off\|sound\|watch <w>\|unwatch <w>\|list\|test]` | Manage keyword alerts and optional bell sound |
| `/trigger` | `/trigger [list\|add <pat> => <act>\|toggle <id>\|del <id>]` | Manage regex automation triggers |
| `/ticker` | `/ticker [list\|add <sec> <cmd>\|del <id>]` | Manage repeating timed tasks |
| `/clear` | `/clear` | Clear the chat display (preserves search history) |
| `/help` | `/help` | List all registered commands |
| `/quit` | `/quit` | Gracefully stop all MCP servers and exit |

## Interactive Sidebar Actions

Selecting a node in the MCP Explorer `Tree` sidebar prefills `#input_bar`:
- **Tool node** → `/call <tool_name> {}` (uses `server__tool` when colliding)
- **Resource node** → `/read <uri>`
- **Prompt node** → `/prompts <name>`
- **Stopped server hint** → `/servers start <name>`
