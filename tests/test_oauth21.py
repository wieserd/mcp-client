"""Tests for OAuth 2.1 PKCE generation, auth URLs, token refresh, and HTTP transport integration."""

import asyncio
import json
import time

import httpx

from core.mcp_client import MCPClientSession
from core.mcp_oauth import (
    OAuth21Config,
    OAuth21TokenManager,
    build_authorization_url,
    generate_pkce_pair,
)


def test_pkce_pair_and_authorization_url():
    verifier, challenge = generate_pkce_pair()
    assert len(verifier) >= 43
    assert challenge and "=" not in challenge

    cfg = OAuth21Config(
        client_id="cli-app",
        authorization_url="https://auth.example.com/authorize",
        token_url="https://auth.example.com/token",
        scopes=["mcp:read", "mcp:tools"],
    )
    url = build_authorization_url(cfg, state="xyz", code_challenge=challenge)
    assert "code_challenge_method=S256" in url
    assert "client_id=cli-app" in url
    assert "scope=mcp%3Aread+mcp%3Atools" in url


def test_oauth21_auto_refresh_with_streamable_http(tmp_path):
    cache_file = tmp_path / "tokens.json"
    cache_file.write_text(
        json.dumps({
            "access_token": "expired-token",
            "refresh_token": "ref-123",
            "expires_at": time.time() - 60,
        }),
        encoding="utf-8",
    )

    seen_auth = []
    refreshed = [False]

    def handler(req: httpx.Request) -> httpx.Response:
        if str(req.url) == "https://auth.example.com/token":
            refreshed[0] = True
            return httpx.Response(200, json={
                "access_token": "fresh-token",
                "refresh_token": "ref-456",
                "expires_in": 3600,
            })
        seen_auth.append(req.headers.get("authorization"))
        body = json.loads(req.content.decode())
        method = body.get("method")
        rid = body.get("id")
        if method == "initialize":
            return httpx.Response(200, headers={"content-type": "application/json"}, json={"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "oa", "version": "1"}}})
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method in ("tools/list", "resources/list", "prompts/list"):
            k = method.split("/")[0]
            return httpx.Response(200, headers={"content-type": "application/json"}, json={"jsonrpc": "2.0", "id": rid, "result": {k: []}})
        return httpx.Response(404)

    async def run():
        cfg = OAuth21Config(
            client_id="cli-app",
            token_url="https://auth.example.com/token",
            authorization_url="https://auth.example.com/authorize",
            token_cache_path=str(cache_file),
        )
        token_mgr = OAuth21TokenManager(cfg)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        s = MCPClientSession(
            "oa",
            transport="http",
            url="https://mcp.example.com/rpc",
            http_client=client,
            oauth_manager=token_mgr,
        )
        assert await s.start()
        assert refreshed[0] is True
        assert all(a == "Bearer fresh-token" for a in seen_auth)
        saved = json.loads(cache_file.read_text(encoding="utf-8"))
        assert saved["access_token"] == "fresh-token"
        await s.stop()
        await client.aclose()

    asyncio.run(run())
