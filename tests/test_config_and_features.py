"""Tests for config loading, macros, notifications, and script triggers."""

from pathlib import Path

from config.loader import load_config
from features.macros import MacroManager
from features.notifications import NotificationManager
from features.scripting import ScriptManager


def test_load_config_defaults_on_missing_file(tmp_path: Path):
    cfg = load_config(tmp_path / "missing.yaml")
    assert cfg.ui.theme == "default"
    assert cfg.ui.show_sidebar is True
    assert cfg.llm.provider == "mock"
    assert cfg.llm.max_tool_iterations == 8
    assert cfg.llm.max_history_messages == 40
    assert cfg.mcp_servers == {}


def test_load_config_invalid_yaml_falls_back(tmp_path: Path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("llm: [unclosed", encoding="utf-8")
    cfg = load_config(bad)
    assert cfg.llm.enabled is True
    assert cfg.ui.show_status_bar is True


def test_load_config_remote_server_and_legacy_sidebar_key(tmp_path: Path):
    path = tmp_path / "settings.yaml"
    path.write_text(
        """
mcpServers:
  remote:
    url: "https://example.com/mcp"
    headers:
      Authorization: "Bearer ${TOK}"
  sse_srv:
    transport: "sse"
    url: "https://example.com/sse"
ui:
  show_user_list: false
llm:
  provider: "anthropic"
  api_key_env: "MY_KEY"
  system_prompt: "Be concise"
  temperature: 0.2
  max_tool_iterations: 4
  max_history_messages: 12
""",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.ui.show_sidebar is False
    assert cfg.mcp_servers["remote"].transport == "http"
    assert cfg.mcp_servers["sse_srv"].transport == "sse"
    assert cfg.llm.provider == "anthropic"
    assert cfg.llm.api_key_env == "MY_KEY"
    assert cfg.llm.system_prompt == "Be concise"
    assert cfg.llm.temperature == 0.2
    assert cfg.llm.max_tool_iterations == 4
    assert cfg.llm.max_history_messages == 12


def test_macro_expand_parameters_chaining_and_backslashes():
    mm = MacroManager({
        "echo_all": '/call echo {"message": "$*"}',
        "pair": "/a $1; /b $2",
    })
    assert mm.expand("echo_all", [r"C:\Users\1\test"]) == [
        '/call echo {"message": "C:\\Users\\1\\test"}'
    ]
    assert mm.expand("pair", ["foo", "bar"]) == ["/a foo", "/b bar"]


def test_notifications_and_triggers():
    alerts = []
    mgr = NotificationManager(app=None, enabled=True, sound=False)
    mgr.notify = lambda msg, title="", severity="": alerts.append((title, msg, severity))
    assert mgr.add_keyword("error")
    assert mgr.check_incoming("fatal ERROR occurred") == "error"
    assert mgr.check_incoming("everything fine") is None
    assert len(alerts) == 1

    scripts = ScriptManager()
    tid = scripts.add_trigger(r"result=(\d+)", "/call echo {\"message\": \"$1\"}", one_shot=True)
    cmds = scripts.evaluate_triggers("done result=42")
    assert cmds == ['/call echo {"message": "42"}']
    assert scripts.remove_trigger(tid) is False
