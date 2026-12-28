"""Tests for AIToolAgent multi-step tool loops, streaming, config, and providers."""

import asyncio
import json
from pathlib import Path

import httpx

from config.loader import LLMConfig
from core.llm_agent import AIToolAgent
from core.server_manager import MCPServerManager

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_ollama_streaming_temperature_tool_name_and_rollback():
    async def run():
        mgr = MCPServerManager()
        mgr.register_server("sample", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await mgr.start_server("sample")
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode())
            seen.append(body)
            if len(seen) == 1:
                ndjson = json.dumps({"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "math_eval", "arguments": {"expression": "6 * 7"}}}]}}) + "\n"
            elif len(seen) == 2:
                ndjson = "\n".join([
                    json.dumps({"message": {"role": "assistant", "content": "Answer: "}}),
                    json.dumps({"message": {"role": "assistant", "content": "42"}}),
                ]) + "\n"
            else:
                return httpx.Response(500, text="boom")
            return httpx.Response(200, headers={"content-type": "application/x-ndjson"}, text=ndjson)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        agent = AIToolAgent(
            LLMConfig(provider="ollama", temperature=0.25, system_prompt="Be terse", max_retries=0),
            mgr,
            http_client=client,
        )
        chunks = []
        reply = await agent.process_user_message("6*7?", on_chunk=chunks.append)
        assert reply == "Answer: 42"
        assert chunks == ["Answer: ", "42"]
        assert seen[0]["options"]["temperature"] == 0.25
        assert seen[0]["messages"][0] == {"role": "system", "content": "Be terse"}
        assert any(m.get("role") == "tool" and m.get("tool_name") == "math_eval" for m in seen[1]["messages"])

        hist_len = len(agent.conversation_history)
        err = await agent.process_user_message("will fail")
        assert "500" in err
        assert len(agent.conversation_history) == hist_len

        await client.aclose()
        await mgr.stop_all()

    asyncio.run(run())


def test_openai_sse_chunked_tools_json_error_recovery_and_pruning(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-test")

    async def run():
        mgr = MCPServerManager()
        mgr.register_server("sample", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await mgr.start_server("sample")
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            assert req.headers.get("authorization") == "Bearer sk-env-test"
            seen.append(json.loads(req.content.decode()))
            if len(seen) == 1:
                sse = "\n\n".join([
                    "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "math_", "arguments": "{bad"}}]}}]}),
                    "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "eval", "arguments": " json"}}]}}]}),
                    "data: [DONE]",
                ]) + "\n\n"
            else:
                sse = "\n\n".join([
                    "data: " + json.dumps({"choices": [{"delta": {"content": "Recovered"}}]}),
                    "data: [DONE]",
                ]) + "\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        agent = AIToolAgent(
            LLMConfig(provider="openai", temperature=0.3, max_history_messages=4),
            mgr,
            http_client=client,
        )
        assert agent.get_api_key_source() == "env:OPENAI_API_KEY (set)"
        chunks = []
        reply = await agent.process_user_message("hi", on_chunk=chunks.append)
        assert reply == "Recovered"
        assert chunks == ["Recovered"]
        assert seen[0]["temperature"] == 0.3
        assert "Invalid JSON arguments" in seen[1]["messages"][-1]["content"]

        agent.conversation_history = [{"role": "user", "content": f"m{i}"} for i in range(10)]
        agent._prune_history()
        assert len(agent.conversation_history) == 4

        await client.aclose()
        await mgr.stop_all()

    asyncio.run(run())


def test_anthropic_sse_tool_loop_and_extract_tool_text(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-env-test")

    async def run():
        mgr = MCPServerManager()
        mgr.register_server("sample", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await mgr.start_server("sample")
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            assert str(req.url) == "https://api.anthropic.com/v1/messages"
            assert req.headers.get("x-api-key") == "ant-env-test"
            seen.append(json.loads(req.content.decode()))
            if len(seen) == 1:
                sse = "\n\n".join([
                    "data: " + json.dumps({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "tu1", "name": "echo"}}),
                    "data: " + json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"message": "ok"}'}}),
                    "data: " + json.dumps({"type": "message_stop"}),
                ]) + "\n\n"
            else:
                sse = "\n\n".join([
                    "data: " + json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Echo: ok"}}),
                    "data: " + json.dumps({"type": "message_stop"}),
                ]) + "\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        agent = AIToolAgent(
            LLMConfig(provider="anthropic", model="claude-3-5-sonnet-latest", system_prompt="Sys", temperature=0.4),
            mgr,
            http_client=client,
        )
        chunks = []
        reply = await agent.process_user_message("echo ok", on_chunk=chunks.append)
        assert reply == "Echo: ok"
        assert chunks == ["Echo: ok"]
        assert seen[0]["system"] == "Sys"
        assert seen[0]["temperature"] == 0.4
        assert seen[1]["messages"][-1]["content"][0]["type"] == "tool_result"

        err_img = agent._extract_tool_text({
            "isError": True,
            "content": [{"type": "image", "mimeType": "image/png", "data": "AAAA"}],
        })
        assert err_img.startswith("[Tool Error]") and "image/png" in err_img

        await client.aclose()
        await mgr.stop_all()

    asyncio.run(run())


def test_tool_payload_capping_and_transient_retry():
    async def run():
        mgr = MCPServerManager()
        mgr.register_server("sample", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await mgr.start_server("sample")
        attempts = [0]

        def handler(req: httpx.Request) -> httpx.Response:
            attempts[0] += 1
            if attempts[0] == 1:
                return httpx.Response(503, text="service unavailable")
            if attempts[0] == 2:
                return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "echo", "arguments": {"message": "X" * 500}}}]}})
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "ok"}})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        agent = AIToolAgent(
            LLMConfig(provider="ollama", max_tool_output_chars=100, max_retries=2),
            mgr,
            http_client=client,
        )
        reply = await agent.process_user_message("echo lots")
        assert reply == "ok"
        assert attempts[0] == 3
        tool_msg = next(m for m in agent.conversation_history if m.get("role") == "tool")
        assert "[truncated " in tool_msg["content"]
        await client.aclose()
        await mgr.stop_all()

    asyncio.run(run())


def test_hitl_tool_approval_gates():
    async def run():
        mgr = MCPServerManager()
        mgr.register_server("sample", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await mgr.start_server("sample")
        # Mark math_eval with destructiveHint annotation
        s = mgr.get_server("sample")
        for t in s.tools:
            if t["name"] == "math_eval":
                t["annotations"] = {"destructiveHint": True}

        step = [0]

        def handler(req: httpx.Request) -> httpx.Response:
            step[0] += 1
            if step[0] == 1:
                return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "math_eval", "arguments": {"expression": "2+2"}}}]}})
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "done"}})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        agent = AIToolAgent(LLMConfig(provider="ollama", protected_tools=["echo"]), mgr, http_client=client)

        # 1. No callback -> denied
        await agent.process_user_message("run math")
        assert "approval required" in agent.conversation_history[-2]["content"].lower()

        # 2. Denied callback -> denied by user
        step[0] = 0
        agent.conversation_history.clear()
        async def deny(name, args):
            return False
        await agent.process_user_message("run math", on_approve=deny)
        assert "denied by user" in agent.conversation_history[-2]["content"].lower()

        # 3. Approved callback -> executes normally
        step[0] = 0
        agent.conversation_history.clear()
        async def approve(name, args):
            return name == "math_eval"
        await agent.process_user_message("run math", on_approve=approve)
        assert agent.conversation_history[-2]["content"] == "4"

        await client.aclose()
        await mgr.stop_all()

    asyncio.run(run())
