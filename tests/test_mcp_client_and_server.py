"""Tests for sample_server, MCPClientSession, transports, and MCPServerManager."""

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from core.mcp_client import MCPClientSession
from core.server_manager import MCPServerManager

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_sample_server_math_bounds_and_prompts_get():
    async def run():
        s = MCPClientSession("sample", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await s.start()
        try:
            res = await s.call_tool("math_eval", {"expression": "25 * 4 + 10"})
            assert res["content"][0]["text"] == "110"

            t0 = time.monotonic()
            res = await s.call_tool("math_eval", {"expression": "9 ** 9 ** 9"})
            assert time.monotonic() - t0 < 1.0
            assert "safe bounds" in res["content"][0]["text"].lower()

            res = await s.call_tool("math_eval", {"expression": "True + 1"})
            assert "error" in res["content"][0]["text"].lower()

            res = await s.call_tool("math_eval", {"expression": "1+" * 300 + "1"})
            assert "maximum length" in res["content"][0]["text"].lower()

            res = await s.call_tool("math_eval", {"expression": " + ".join(["1"] * 60)})
            assert "maximum complexity" in res["content"][0]["text"].lower()

            prompt = await s.get_prompt("system_check")
            assert prompt["messages"][0]["role"] == "user"

            with pytest.raises(RuntimeError, match="-32602"):
                await s.get_prompt("does_not_exist")
        finally:
            await s.stop()

    asyncio.run(run())


def test_large_payload_and_stderr_capture_and_crash_handling():
    async def run():
        # 1. >64 KiB payload
        s = MCPClientSession("sample", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await s.start()
        try:
            big = "A" * 131072
            res = await s.call_tool("echo", {"message": big})
            assert len(res["content"][0]["text"]) > 131072
            assert s.status == "connected"
        finally:
            await s.stop()

        # 2. stderr capture on startup failure
        bad_code = 'import sys; sys.stderr.write("boom: missing dep\\n"); sys.stderr.flush(); sys.exit(1)'
        bad = MCPClientSession("bad", "python3", ["-u", "-c", bad_code], cwd=str(REPO_ROOT))
        assert not await bad.start()
        assert bad.status == "error"
        assert "boom: missing dep" in (bad.last_error or "")
        assert "boom: missing dep" in bad.get_stderr_logs()

        # 3. Unexpected crash fails pending request immediately
        hang_code = """
import json, sys, time
for line in sys.stdin:
    req = json.loads(line)
    m = req.get("method")
    if m == "initialize":
        print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"t","version":"1"}}}), flush=True)
    elif m in ("tools/list","resources/list","prompts/list"):
        k = m.split("/")[0]
        print(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{k:[]}}), flush=True)
    elif m == "hang":
        time.sleep(60)
"""
        crash = MCPClientSession("crash", "python3", ["-u", "-c", hang_code], cwd=str(REPO_ROOT))
        assert await crash.start()
        t0 = time.monotonic()
        pending = asyncio.create_task(crash.send_request("hang", timeout=30.0))
        await asyncio.sleep(0.05)
        crash.process.kill()
        with pytest.raises(RuntimeError):
            await pending
        assert time.monotonic() - t0 < 2.0
        assert crash.status == "error"
        await crash.stop()

    asyncio.run(run())


def test_spec_compliance_pagination_ping_and_list_changed():
    server_code = """
import json, sys

extra = False
ping_ok = False
caps_seen = None

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    rid = msg.get("id")
    if m == "initialize":
        caps_seen = msg.get("params", {}).get("capabilities")
        send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"spec","version":"1"}}})
    elif m == "tools/list":
        cursor = (msg.get("params") or {}).get("cursor")
        if cursor is None:
            tools = [{"name":"t1","description":"one"}]
            if extra:
                tools.append({"name":"t3","description":"three"})
            send({"jsonrpc":"2.0","id":rid,"result":{"tools":tools,"nextCursor":"page2"}})
        elif cursor == "page2":
            send({"jsonrpc":"2.0","id":rid,"result":{"tools":[{"name":"t2","description":"two"}]}})
    elif m in ("resources/list","prompts/list"):
        k = m.split("/")[0]
        send({"jsonrpc":"2.0","id":rid,"result":{k:[]}})
    elif m == "trigger_events":
        send({"jsonrpc":"2.0","id":"srv-ping","method":"ping"})
        send({"jsonrpc":"2.0","id":rid,"result":{"ok":True}})
    elif rid == "srv-ping":
        ping_ok = (msg.get("result") == {})
        extra = True
        send({"jsonrpc":"2.0","method":"notifications/tools/list_changed"})
    elif m == "check_state":
        send({"jsonrpc":"2.0","id":rid,"result":{"ping_ok":ping_ok,"caps_seen":caps_seen}})
"""

    async def run():
        s = MCPClientSession("spec", "python3", ["-u", "-c", server_code], cwd=str(REPO_ROOT))
        assert await s.start()
        try:
            assert [t["name"] for t in s.tools] == ["t1", "t2"]
            await s.send_request("trigger_events")
            await asyncio.sleep(0.2)
            state = await s.send_request("check_state")
            assert state["caps_seen"] == {}
            assert state["ping_ok"] is True
            assert sorted(t["name"] for t in s.tools) == ["t1", "t2", "t3"]
        finally:
            await s.stop()

    asyncio.run(run())


def test_streamable_http_transport_and_env_headers(monkeypatch):
    monkeypatch.setenv("TEST_MCP_TOKEN", "tok-123")
    seen_session_ids = []
    seen_auth = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        seen_session_ids.append(request.headers.get("mcp-session-id"))
        body = json.loads(request.content.decode())
        method = body.get("method")
        rid = body.get("id")
        if method == "initialize":
            return httpx.Response(
                200,
                headers={"content-type": "application/json", "mcp-session-id": "sess-9"},
                json={"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "http", "version": "1"}}},
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            sse = "data: " + json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"tools": [{"name": "ping_tool", "description": "p"}]}}) + "\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)
        if method in ("resources/list", "prompts/list"):
            k = method.split("/")[0]
            return httpx.Response(200, headers={"content-type": "application/json"}, json={"jsonrpc": "2.0", "id": rid, "result": {k: []}})
        if method == "tools/call":
            return httpx.Response(200, headers={"content-type": "application/json"}, json={"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "pong"}]}})
        return httpx.Response(404)

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        s = MCPClientSession(
            "remote",
            transport="http",
            url="https://mock.mcp/rpc",
            headers={"Authorization": "Bearer ${TEST_MCP_TOKEN}"},
            http_client=client,
        )
        assert await s.start()
        assert [t["name"] for t in s.tools] == ["ping_tool"]
        res = await s.call_tool("ping_tool", {})
        assert res["content"][0]["text"] == "pong"
        assert all(a == "Bearer tok-123" for a in seen_auth)
        assert "sess-9" in seen_session_ids
        await s.stop()
        await client.aclose()

    asyncio.run(run())


def test_server_manager_collision_disambiguation():
    async def run():
        mgr = MCPServerManager()
        mgr.register_server("s1", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        mgr.register_server("s2", "python3", ["-u", "assets/sample_server.py"], cwd=str(REPO_ROOT))
        assert await mgr.start_server("s1")
        assert await mgr.start_server("s2")
        try:
            with pytest.raises(ValueError, match="ambiguous"):
                await mgr.call_tool("echo", {"message": "nope"})

            r1 = await mgr.call_tool("s1__echo", {"message": "hi"})
            r2 = await mgr.call_tool("s2:echo", {"message": "yo"})
            assert r1["content"][0]["text"] == "Echo: hi"
            assert r2["content"][0]["text"] == "Echo: yo"
        finally:
            await mgr.stop_all()

    asyncio.run(run())
