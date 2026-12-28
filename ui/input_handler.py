"""Input handling, history support, and smart autocompletion for the MCP terminal client."""

from __future__ import annotations
from textual.binding import Binding
from textual.widgets import Input


SUBCOMMANDS: dict[str, list[str]] = {
    "log": ["on", "off", "status"],
    "macro": ["list", "set", "del"],
    "notify": ["on", "off", "sound", "watch", "unwatch", "list", "test"],
    "trigger": ["list", "add", "del", "toggle"],
    "ticker": ["list", "add", "del"],
    "status": ["bar"],
    "servers": ["list", "start", "stop", "add", "logs", "toggle"],
    "sidebar": ["toggle", "refresh"],
    "explorer": ["toggle", "refresh"],
    "llm": ["status", "toggle", "provider", "model", "clear"],
}


class HistoryInput(Input):
    """An Input widget that supports cycling through command history and Tab autocompletion."""

    BINDINGS = [
        Binding("up", "history_up", "Previous command", show=False),
        Binding("down", "history_down", "Next command", show=False),
        Binding("escape", "clear_input", "Clear input", show=False),
        Binding("tab", "autocomplete", "Autocomplete", priority=True, show=True),
        Binding("ctrl+f", "app.toggle_search", "Search Scrollback", priority=True, show=False),
    ]

    def __init__(self, *args, max_history: int = 100, **kwargs):
        super().__init__(*args, **kwargs)
        self.history: list[str] = []
        self.history_index: int = -1
        self._draft: str = ""
        self.max_history = max_history

        self._tab_candidates: list[str] = []
        self._tab_index: int = -1
        self._tab_base: str = ""

    def _reset_tab_cycle(self) -> None:
        self._tab_candidates = []
        self._tab_index = -1
        self._tab_base = ""

    def _watch_value(self, value: str) -> None:
        super()._watch_value(value)
        if self._tab_candidates and self._tab_index != -1:
            expected = f"{self._tab_base}{self._tab_candidates[self._tab_index]} "
            expected_nospace = f"{self._tab_base}{self._tab_candidates[self._tab_index]}"
            if value != expected and value != expected_nospace:
                self._reset_tab_cycle()

    def add_history(self, text: str) -> None:
        """Adds a line to the command history."""
        cleaned = text.strip()
        if not cleaned:
            return
        if not self.history or self.history[-1] != cleaned:
            self.history.append(cleaned)
            if len(self.history) > self.max_history:
                self.history.pop(0)
        self.history_index = -1
        self._draft = ""
        self._reset_tab_cycle()

    def action_history_up(self) -> None:
        """Cycle backwards to an older command."""
        if not self.history:
            return
        self._reset_tab_cycle()
        if self.history_index == -1:
            self._draft = self.value
            self.history_index = len(self.history) - 1
        elif self.history_index > 0:
            self.history_index -= 1
        self.value = self.history[self.history_index]
        self.cursor_position = len(self.value)

    def action_history_down(self) -> None:
        """Cycle forwards to a newer command or back to draft."""
        if not self.history or self.history_index == -1:
            return
        self._reset_tab_cycle()
        if self.history_index < len(self.history) - 1:
            self.history_index += 1
            self.value = self.history[self.history_index]
        else:
            self.history_index = -1
            self.value = self._draft
        self.cursor_position = len(self.value)

    def action_clear_input(self) -> None:
        """Clears the input bar and resets state."""
        self.value = ""
        self.history_index = -1
        self._draft = ""
        self._reset_tab_cycle()

    def _get_available_commands(self) -> list[str]:
        """Returns all registered commands plus user-defined macros."""
        from core.commands import COMMAND_REGISTRY
        commands = set(COMMAND_REGISTRY.keys())
        macros_mgr = getattr(self.app, "macros", None)
        if macros_mgr:
            commands.update(macros_mgr.list_macros())
        return sorted(commands)

    def _get_server_names(self, running_only: bool = False) -> list[str]:
        """Returns registered or running MCP server names."""
        mgr = getattr(self.app, "server_manager", None)
        if not mgr:
            return []
        if running_only:
            return [name for name, session in mgr.servers.items() if session.status == "connected"]
        return list(mgr.servers.keys())

    def _get_tool_names(self) -> list[str]:
        """Returns all tool names available across connected MCP servers (qualified on collision)."""
        mgr = getattr(self.app, "server_manager", None)
        if not mgr:
            return []
        return sorted({
            t.get("_qualified_name") if t.get("_has_collision") else t.get("name")
            for t in mgr.get_all_tools()
            if t.get("name")
        })

    def _get_resource_uris(self) -> list[str]:
        """Returns all resource URIs available across connected MCP servers."""
        mgr = getattr(self.app, "server_manager", None)
        if not mgr or not hasattr(mgr, "get_all_resources"):
            return []
        return sorted({r.get("uri", "") for r in mgr.get_all_resources() if r.get("uri")})

    def _get_prompt_names(self) -> list[str]:
        """Returns all prompt names available across connected MCP servers."""
        mgr = getattr(self.app, "server_manager", None)
        if not mgr or not hasattr(mgr, "get_all_prompts"):
            return []
        return sorted({p.get("name", "") for p in mgr.get_all_prompts() if p.get("name")})

    def _apply_completion(self, base: str, matches: list[str]) -> None:
        """Applies the first completion match and initializes Tab cycling if multiple match."""
        if not matches:
            return
        self.value = f"{base}{matches[0]} "
        self.cursor_position = len(self.value)
        if len(matches) > 1:
            self._tab_base = base
            self._tab_candidates = matches
            self._tab_index = 0
        else:
            self._reset_tab_cycle()

    def action_autocomplete(self) -> None:
        """Autocompletes commands, subcommands, and MCP tools/servers/resources/prompts on Tab."""
        if self._tab_candidates and self._tab_index != -1:
            if len(self._tab_candidates) > 1:
                self._tab_index = (self._tab_index + 1) % len(self._tab_candidates)
                candidate = self._tab_candidates[self._tab_index]
                self.value = f"{self._tab_base}{candidate} "
                self.cursor_position = len(self.value)
                return
            self._reset_tab_cycle()

        text = self.value
        if not text.startswith("/"):
            return

        # 1. Top-level command or macro completion
        if " " not in text:
            prefix = text[1:].lower()
            matches = [cmd for cmd in self._get_available_commands() if cmd.lower().startswith(prefix)]
            self._apply_completion("/", matches)
            return

        # 2. Subcommand and dynamic argument completion
        parts = text[1:].split()
        trailing_space = text.endswith(" ")
        cmd_name = parts[0].lower()

        def _arg_context(min_parts: int = 1) -> tuple[str, str]:
            prefix = "" if trailing_space else (parts[-1].lower() if len(parts) > min_parts else "")
            base_tokens = parts[:-1] if (len(parts) > min_parts and not trailing_space) else parts
            return f"/{' '.join(base_tokens)} ", prefix

        if cmd_name in ("call", "tools"):
            base, prefix = _arg_context(1)
            self._apply_completion(base, [t for t in self._get_tool_names() if t.lower().startswith(prefix)])
        elif cmd_name == "read":
            base, prefix = _arg_context(1)
            self._apply_completion(base, [u for u in self._get_resource_uris() if u.lower().startswith(prefix)])
        elif cmd_name == "prompts":
            base, prefix = _arg_context(1)
            self._apply_completion(base, [p for p in self._get_prompt_names() if p.lower().startswith(prefix)])
        elif cmd_name == "servers" and len(parts) >= 2 and (len(parts) > 2 or trailing_space):
            subcmd = parts[1].lower()
            if subcmd in ("start", "connect", "logs", "stderr"):
                base, prefix = _arg_context(2)
                self._apply_completion(base, [s for s in self._get_server_names(False) if s.lower().startswith(prefix)])
            elif subcmd in ("stop", "disconnect"):
                base, prefix = _arg_context(2)
                self._apply_completion(base, [s for s in self._get_server_names(True) if s.lower().startswith(prefix)])
        elif cmd_name in SUBCOMMANDS:
            sub_prefix = "" if trailing_space else (parts[1].lower() if len(parts) > 1 else "")
            matches = [s for s in SUBCOMMANDS[cmd_name] if s.lower().startswith(sub_prefix)]
            self._apply_completion(f"/{cmd_name} ", matches)
