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
            assert state["caps_seen"] == {"roots": {"listChanged": True}}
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


def test_mcp_roots_list_and_list_changed(tmp_path: Path):
    server_code = """
import json, sys

roots_seen = None
roots_changed = False

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    rid = msg.get("id")
    if m == "initialize":
        send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"r","version":"1"}}})
    elif m in ("tools/list","resources/list","prompts/list"):
        k = m.split("/")[0]
        send({"jsonrpc":"2.0","id":rid,"result":{k:[]}})
    elif m == "ask_roots":
        send({"jsonrpc":"2.0","id":"srv-roots","method":"roots/list"})
        send({"jsonrpc":"2.0","id":rid,"result":{"ok":True}})
    elif rid == "srv-roots":
        roots_seen = msg.get("result", {}).get("roots", [])
    elif m == "notifications/roots/list_changed":
        roots_changed = True
    elif m == "state":
        send({"jsonrpc":"2.0","id":rid,"result":{"roots_seen":roots_seen,"roots_changed":roots_changed}})
"""

    async def run():
        mgr = MCPServerManager(roots=[str(tmp_path)])
        s = mgr.register_server("r", "python3", ["-u", "-c", server_code], cwd=str(REPO_ROOT))
        assert await s.start()
        try:
            await s.send_request("ask_roots")
            await asyncio.sleep(0.1)
            new_dir = tmp_path / "sub"
            new_dir.mkdir()
            await mgr.add_root(str(new_dir))
            await asyncio.sleep(0.1)
            st = await s.send_request("state")
            assert len(st["roots_seen"]) == 1
            assert st["roots_seen"][0]["uri"] == tmp_path.resolve().as_uri()
            assert st["roots_changed"] is True
        finally:
            await mgr.stop_all()

    asyncio.run(run())


def test_progress_log_and_elicitation_callbacks():
    server_code = """
import json, sys

elicit_res = None

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    rid = msg.get("id")
    if m == "initialize":
        send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"ev","version":"1"}}})
    elif m in ("tools/list","resources/list","prompts/list"):
        k = m.split("/")[0]
        send({"jsonrpc":"2.0","id":rid,"result":{k:[]}})
    elif m == "emit_events":
        send({"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1,"total":2,"message":"halfway"}})
        send({"jsonrpc":"2.0","method":"notifications/message","params":{"level":"warning","data":"disk low"}})
        send({"jsonrpc":"2.0","id":"el-1","method":"elicitation/create","params":{"message":"Confirm?"}})
        send({"jsonrpc":"2.0","id":rid,"result":{"ok":True}})
    elif rid == "el-1":
        elicit_res = msg.get("result")
    elif m == "state":
        send({"jsonrpc":"2.0","id":rid,"result":{"elicit_res":elicit_res}})
"""

    async def run():
        progress_events = []
        log_events = []

        # 1. Default elicitation declines cleanly
        s = MCPClientSession(
            "ev",
            "python3",
            ["-u", "-c", server_code],
            cwd=str(REPO_ROOT),
            on_progress=lambda n, p: progress_events.append((n, p)),
            on_log=lambda n, p: log_events.append((n, p)),
        )
        assert await s.start()
        await s.send_request("emit_events")
        await asyncio.sleep(0.1)
        st = await s.send_request("state")
        assert st["elicit_res"] == {"action": "decline"}
        assert progress_events and progress_events[0][1]["message"] == "halfway"
        assert log_events and log_events[0][1]["data"] == "disk low"
        await s.stop()

        # 2. Custom elicitation handler returns accept
        async def handle_elicit(name, params):
            return {"action": "accept", "content": {"confirmed": True}}

        s2 = MCPClientSession(
            "ev2",
            "python3",
            ["-u", "-c", server_code],
            cwd=str(REPO_ROOT),
            on_elicitation=handle_elicit,
        )
        assert await s2.start()
        await s2.send_request("emit_events")
        await asyncio.sleep(0.1)
        st2 = await s2.send_request("state")
        assert st2["elicit_res"] == {"action": "accept", "content": {"confirmed": True}}
        await s2.stop()

    asyncio.run(run())


def test_sampling_controller_and_rate_limit():
    from config.loader import LLMConfig
    from core.llm_agent import AIToolAgent
    from core.sampling import SamplingController

    server_code = """
import json, sys

results = []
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
        send({"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"sp","version":"1"}}})
    elif m in ("tools/list","resources/list","prompts/list"):
        k = m.split("/")[0]
        send({"jsonrpc":"2.0","id":rid,"result":{k:[]}})
    elif m == "sample_twice":
        send({"jsonrpc":"2.0","id":"s1","method":"sampling/createMessage","params":{"messages":[{"role":"user","content":{"type":"text","text":"hello"}}],"maxTokens":20}})
        send({"jsonrpc":"2.0","id":"s2","method":"sampling/createMessage","params":{"messages":[{"role":"user","content":{"type":"text","text":"again"}}],"maxTokens":20}})
        send({"jsonrpc":"2.0","id":rid,"result":{"ok":True}})
    elif rid in ("s1", "s2"):
        results.append(msg)
    elif m == "state":
        send({"jsonrpc":"2.0","id":rid,"result":{"caps_seen":caps_seen,"results":results}})
"""

    async def run():
        mgr = MCPServerManager()
        agent = AIToolAgent(LLMConfig(provider="mock"), mgr)
        ctrl = SamplingController(agent, max_tokens=20, rate_limit_per_min=1)
        s = MCPClientSession("sp", "python3", ["-u", "-c", server_code], cwd=str(REPO_ROOT), on_sampling=ctrl.handle_create_message)
        assert await s.start()
        try:
            await s.send_request("sample_twice")
            await asyncio.sleep(0.2)
            st = await s.send_request("state")
            assert "sampling" in st["caps_seen"]
            assert len(st["results"]) == 2
            assert any("result" in r for r in st["results"])
            assert any(r.get("error", {}).get("code") == -32000 for r in st["results"])
        finally:
            await s.stop()

    asyncio.run(run())
