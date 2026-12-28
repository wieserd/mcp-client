"""Tests for headless CLI runner."""

import asyncio
import json

from main import parse_args, run_headless


def test_headless_cli_json_output(capsys):
    args = parse_args(["--headless", "--prompt", "What is 6 * 7?", "--provider", "mock", "--json"])
    code = asyncio.run(run_headless(args))
    assert code == 0
    out = capsys.readouterr().out.strip()
    data = json.loads(out)
    assert data["ok"] is True
    assert data["provider"] == "mock"
    assert "42" in data["reply"]
    assert any(s["name"] == "sample" and s["status"] == "connected" for s in data["servers"])


def test_headless_cli_requires_prompt(capsys):
    args = parse_args(["--headless"])
    code = asyncio.run(run_headless(args))
    assert code == 1
    assert "--prompt is required" in capsys.readouterr().err
