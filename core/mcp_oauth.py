"""OAuth 2.1 (Authorization Code + PKCE S256 and token refresh) for remote MCP servers."""

from __future__ import annotations
import base64
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx


@dataclass
class OAuth21Config:
    """Configuration for OAuth 2.1 authentication on a remote MCP server."""
    client_id: str = ""
    token_url: str = ""
    authorization_url: str = ""
    scopes: list[str] = field(default_factory=list)
    token_cache_path: str = ""
    redirect_uri: str = "http://127.0.0.1:8765/callback"


def generate_pkce_pair() -> tuple[str, str]:
    """Generates an RFC 7636 S256 (code_verifier, code_challenge) tuple."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorization_url(config: OAuth21Config, state: str, code_challenge: str) -> str:
    """Builds an OAuth 2.1 authorization URL with PKCE S256 parameters."""
    params = {
        "response_type": "code",
        "client_id": config.client_id,
        "redirect_uri": config.redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if config.scopes:
        params["scope"] = " ".join(config.scopes)
    sep = "&" if "?" in config.authorization_url else "?"
    return f"{config.authorization_url}{sep}{urlencode(params)}"


class OAuth21TokenManager:
    """Manages cached OAuth 2.1 access tokens with automatic refresh."""

    def __init__(self, config: OAuth21Config, initial_tokens: dict[str, Any] | None = None):
        self.config = config
        self._tokens: dict[str, Any] = dict(initial_tokens) if initial_tokens else {}
        if not self._tokens and config.token_cache_path:
            self._load_cache()

    def _load_cache(self) -> None:
        path = Path(self.config.token_cache_path).expanduser()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._tokens = data
        except (OSError, json.JSONDecodeError):
            pass

    def _save_cache(self) -> None:
        if not self.config.token_cache_path:
            return
        path = Path(self.config.token_cache_path).expanduser()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self._tokens), encoding="utf-8")
            path.chmod(0o600)
        except OSError:
            pass

    def _store_token_response(self, data: dict[str, Any]) -> dict[str, Any]:
        merged = dict(self._tokens)
        merged.update(data)
        expires_in = data.get("expires_in")
        if expires_in is not None:
            merged["expires_at"] = time.time() + max(0, float(expires_in))
        self._tokens = merged
        self._save_cache()
        return self._tokens

    def _is_expired(self, skew_seconds: float = 30.0) -> bool:
        expires_at = self._tokens.get("expires_at")
        if expires_at is None:
            return False
        return time.time() + skew_seconds >= float(expires_at)

    async def exchange_code(
        self,
        client: httpx.AsyncClient,
        code: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        """Exchanges an authorization code + PKCE verifier for access/refresh tokens."""
        resp = await client.post(
            self.config.token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.config.redirect_uri,
                "client_id": self.config.client_id,
                "code_verifier": code_verifier,
            },
        )
        resp.raise_for_status()
        return self._store_token_response(resp.json())

    async def refresh_tokens(self, client: httpx.AsyncClient) -> dict[str, Any]:
        """Refreshes the access token using the stored refresh_token."""
        refresh_token = self._tokens.get("refresh_token")
        if not refresh_token:
            raise RuntimeError("OAuth 2.1 token expired and no refresh_token is available.")
        resp = await client.post(
            self.config.token_url,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.config.client_id,
            },
        )
        resp.raise_for_status()
        return self._store_token_response(resp.json())

    async def get_access_token(self, client: httpx.AsyncClient) -> str:
        """Returns a valid access token, refreshing automatically when expired."""
        access_token = self._tokens.get("access_token", "")
        if access_token and not self._is_expired():
            return str(access_token)
        if self._tokens.get("refresh_token"):
            updated = await self.refresh_tokens(client)
            return str(updated.get("access_token", ""))
        if access_token:
            raise RuntimeError("OAuth 2.1 access token expired and cannot be refreshed.")
        raise RuntimeError("No OAuth 2.1 access token configured.")
