"""Chaos and replay evaluation suite covering adversarial/weird MCP server behaviors."""

import asyncio
from pathlib import Path

from config.loader import LLMConfig
from core.llm_agent import AIToolAgent
from core.mcp_client import MCPClientSession
from core.server_manager import MCPServerManager

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_chaos_garbage_stdout_schema_drift_and_permission_denial():
    weird_server = """
import json, sys

drift = False

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    rid = msg.get("id")
    if m == "initialize":
        sys.stdout.write("NOT JSON BOOT BANNER\\n")
        sys.stdout.flush()
        send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"weird","version":"0.1"}}})
    elif m == "tools/list":
        sys.stdout.write("{broken json\\n")
        sys.stdout.flush()
        if not drift:
            # Missing inputSchema + extra vendor field
            send({"jsonrpc":"2.0","id":rid,"result":{"tools":[{"name":"flaky","description":"no schema","x_vendor":123}]}})
        else:
            send({"jsonrpc":"2.0","id":rid,"result":{"tools":[{"name":"flaky_v2","description":"drifted","inputSchema":{"type":"object","properties":{"x":{"type":"string"}}}}]}})
    elif m in ("resources/list","prompts/list"):
        k = m.split("/")[0]
        send({"jsonrpc":"2.0","id":rid,"result":{k:[]}})
    elif m == "tools/call":
        name = msg.get("params", {}).get("name")
        if name == "flaky":
            # Permission denial via isError flag
            send({"jsonrpc":"2.0","id":rid,"result":{"isError":True,"content":[{"type":"text","text":"Permission denied: read-only scope"}]}})
        elif name == "forbidden":
            send({"jsonrpc":"2.0","id":rid,"error":{"code":-32001,"message":"Access denied"}})
        else:
            send({"jsonrpc":"2.0","id":rid,"result":{"content":[{"type":"text","text":"ok"}]}})
    elif m == "trigger_drift":
        drift = True
        send({"jsonrpc":"2.0","method":"notifications/tools/list_changed"})
        send({"jsonrpc":"2.0","id":rid,"result":{"ok":True}})
"""

    async def run():
        mgr = MCPServerManager()
        s = mgr.register_server("weird", "python3", ["-u", "-c", weird_server], cwd=str(REPO_ROOT))
        assert await s.start()
        try:
            # 1. Schema normalization handles missing inputSchema cleanly
            agent = AIToolAgent(LLMConfig(provider="mock"), mgr)
            schema = agent.format_tools_schema()
            assert schema[0]["function"]["parameters"] == {"type": "object", "properties": {}}

            # 2. Permission denial (isError: True)
            res = await s.call_tool("flaky", {})
            assert "[Tool Error]" in agent._extract_tool_text(res)
            assert "Permission denied" in agent._extract_tool_text(res)

            # 3. JSON-RPC error -32001
            try:
                await s.call_tool("forbidden", {})
                raise AssertionError("Expected RuntimeError for -32001")
            except RuntimeError as exc:
                assert "-32001" in str(exc)

            # 4. Mid-session schema drift via tools/list_changed
            await s.send_request("trigger_drift")
            await asyncio.sleep(0.15)
            assert [t["name"] for t in s.tools] == ["flaky_v2"]
        finally:
            await mgr.stop_all()

    asyncio.run(run())


def test_chaos_five_page_catalog_and_slow_cancel():
    paged_server = """
import json, sys, time

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    rid = msg.get("id")
    if m == "initialize":
        send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"paged","version":"1"}}})
    elif m == "tools/list":
        cur = int((msg.get("params") or {}).get("cursor") or 0)
        res = {"tools": [{"name": f"tool_{cur}", "description": f"page {cur}"}]}
        if cur < 4:
            res["nextCursor"] = str(cur + 1)
        send({"jsonrpc":"2.0","id":rid,"result":res})
    elif m in ("resources/list","prompts/list"):
        k = m.split("/")[0]
        send({"jsonrpc":"2.0","id":rid,"result":{k:[]}})
    elif m == "slow_op":
        time.sleep(5)
        send({"jsonrpc":"2.0","id":rid,"result":{"done":True}})
"""

    async def run():
        s = MCPClientSession("paged", "python3", ["-u", "-c", paged_server], cwd=str(REPO_ROOT))
        assert await s.start()
        try:
            assert [t["name"] for t in s.tools] == [f"tool_{i}" for i in range(5)]

            task = asyncio.create_task(s.send_request("slow_op", timeout=10.0))
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
                raise AssertionError("Expected CancelledError")
            except asyncio.CancelledError:
                pass
        finally:
            await s.stop()

    asyncio.run(run())
