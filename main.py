"""Entry point for the MCP client supporting both interactive TUI and headless CLI modes."""

from __future__ import annotations
import argparse
import asyncio
import json
import sys

from config.loader import load_config
from core.llm_agent import AIToolAgent
from core.server_manager import MCPServerManager


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MCP Client — Terminal AI & Model Context Protocol Client")
    parser.add_argument("--config", type=str, default=None, help="Path to settings.yaml")
    parser.add_argument("--headless", action="store_true", help="Run a single prompt without launching the TUI")
    parser.add_argument("--prompt", type=str, default=None, help="Prompt to execute in --headless mode")
    parser.add_argument("--provider", type=str, default=None, help="Override LLM provider (ollama, openai, anthropic, mock)")
    parser.add_argument("--model", type=str, default=None, help="Override LLM model name")
    parser.add_argument("--json", action="store_true", help="Emit JSON output in --headless mode")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve protected/destructive tools in --headless mode")
    return parser.parse_args(argv)


async def run_headless(args: argparse.Namespace) -> int:
    """Runs a single prompt headlessly against configured MCP servers and LLM provider."""
    if not args.prompt:
        print("Error: --prompt is required with --headless.", file=sys.stderr)
        return 1

    config = load_config(args.config)
    if args.provider:
        config.llm.provider = args.provider
    if args.model:
        config.llm.model = args.model

    mgr = MCPServerManager(roots=getattr(config, "roots", None))
    for s_name, s_def in config.mcp_servers.items():
        mgr.register_server(
            name=s_name,
            command=s_def.command,
            args=s_def.args,
            env=s_def.env,
            transport=getattr(s_def, "transport", "stdio"),
            url=getattr(s_def, "url", "") or None,
            headers=getattr(s_def, "headers", None),
        )

    agent = AIToolAgent(config=config.llm, server_manager=mgr)
    try:
        if mgr.servers:
            await asyncio.gather(*(mgr.start_server(name) for name in mgr.servers))

        async def _approve(_name: str, _args: dict) -> bool:
            return bool(args.auto_approve)

        reply = await agent.process_user_message(args.prompt, on_approve=_approve)

        if args.json:
            payload = {
                "ok": True,
                "provider": config.llm.provider,
                "model": config.llm.model,
                "reply": reply,
                "servers": [
                    {"name": s["name"], "status": s["status"], "tools_count": s["tools_count"]}
                    for s in mgr.list_servers()
                ],
            }
            print(json.dumps(payload))
        else:
            print(reply)
        return 0
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        await agent.close()
        await mgr.stop_all()


def main(argv: list[str] | None = None) -> None:
    """Main entry point for the MCP client."""
    args = parse_args(argv)
    if args.headless:
        sys.exit(asyncio.run(run_headless(args)))

    config = load_config(args.config)
    if args.provider:
        config.llm.provider = args.provider
    if args.model:
        config.llm.model = args.model

    from ui.interface import MCPApp
    app = MCPApp(config=config)
    app.run()


if __name__ == "__main__":
    main()
