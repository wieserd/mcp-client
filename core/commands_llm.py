"""LLM AI assistant and configuration slash commands."""

from __future__ import annotations
from rich.markup import escape
from textual.app import App

from core.command_utils import emit, run_ai_prompt


async def command_ai(app: App, args: list[str]):
    """Prompts the AI model to answer queries and invoke connected MCP tools (Usage: /ai <prompt>)."""
    if not args:
        emit(app, "Usage: /ai <your question or prompt>", "error")
        return
    await run_ai_prompt(app, " ".join(args))


async def command_llm(app: App, args: list[str]):
    """Configures or inspects the LLM AI assistant (Usage: /llm [status|toggle|provider <p>|model <m>|clear])."""
    agent = getattr(app, "llm_agent", None)
    if not agent:
        emit(app, "LLM agent is not initialized.", "error")
        return

    subcmd = args[0].lower() if args else "status"

    if subcmd in ("status", "info"):
        status_color = "bold green" if agent.config.enabled else "bold red"
        status_text = "ENABLED" if agent.config.enabled else "DISABLED"
        key_source = agent.get_api_key_source() if hasattr(agent, "get_api_key_source") else "unknown"
        emit(app, "[bold cyan]LLM AI Assistant Status:[/]")
        emit(app, f"  ● Status: [{status_color}]{status_text}[/]")
        emit(app, f"  ● Provider: [bold white]{escape(agent.config.provider)}[/]")
        emit(app, f"  ● Model: [bold white]{escape(agent.config.model)}[/]")
        emit(app, f"  ● Temperature: [white]{agent.config.temperature}[/]")
        emit(app, f"  ● API Key: [white]{escape(key_source)}[/]")
        emit(app, f"  ● Endpoint: [dim]{escape(agent.config.base_url)}[/dim]")

    elif subcmd == "toggle":
        agent.config.enabled = not agent.config.enabled
        state = "enabled" if agent.config.enabled else "disabled"
        emit(app, f"LLM AI Assistant is now [bold cyan]{state}[/].", "success")

    elif subcmd in ("provider", "set-provider"):
        if len(args) < 2:
            emit(app, "Usage: /llm provider <ollama|openai|anthropic|mock>", "error")
            return
        new_provider = args[1].lower()
        if new_provider not in ("ollama", "openai", "anthropic", "mock"):
            emit(app, f"Invalid provider '{escape(new_provider)}'. Options: ollama, openai, anthropic, mock", "error")
            return
        agent.config.provider = new_provider
        emit(app, f"LLM provider updated to [bold green]{new_provider}[/].", "success")

    elif subcmd in ("model", "set-model"):
        if len(args) < 2:
            emit(app, "Usage: /llm model <model_name>", "error")
            return
        new_model = args[1]
        agent.config.model = new_model
        emit(app, f"LLM model updated to [bold green]{escape(new_model)}[/].", "success")

    elif subcmd in ("clear", "reset"):
        agent.conversation_history.clear()
        emit(app, "LLM conversation history cleared.", "success")

    else:
        emit(app, f"Unknown /llm option: '{escape(subcmd)}'. Usage: /llm [status|toggle|provider <p>|model <m>|clear]", "error")
