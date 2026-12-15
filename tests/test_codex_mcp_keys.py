# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; codex/*/mcp.json keys Codex accepts
# class: U
"""Codex silently drops a plugin MCP server that carries a key its schema rejects.

Observed on Codex 0.177.4: startup_timeout_sec, tool_timeout_sec, required,
default_tools_approval_mode and per-tool approval_mode each make the server
vanish while the plugin still reads as installed. Only these keys are safe.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ACCEPTED = {"type", "command", "args", "url", "env", "cwd"}


def rejected_keys(server: dict) -> set[str]:
    return set(server) - ACCEPTED


def _servers() -> dict[str, dict]:
    found = {}
    for path in sorted((ROOT / "codex").glob("*/mcp.json")):
        for name, server in json.loads(path.read_text(encoding="utf-8"))["mcpServers"].items():
            found[f"{path.parent.name}/{name}"] = server
    return found


@pytest.mark.parametrize("key", ["startup_timeout_sec", "tool_timeout_sec", "required",
                                 "default_tools_approval_mode", "tools", "env_vars", "alwaysLoad"])
def test_the_check_flags_a_key_codex_would_drop(key: str) -> None:
    assert rejected_keys({"type": "stdio", "command": "x", key: 1}) == {key}


def test_every_server_in_every_rendered_mcp_json_uses_only_accepted_keys() -> None:
    servers = _servers()
    assert set(servers) == {"conexus/nexus", "conexus/nexus-catalog", "conexus/sequential-thinking",
                            "sn/serena", "sn/context7"}
    for name, server in servers.items():
        assert not rejected_keys(server), name
        assert ("command" in server) != ("url" in server), name
        assert set(server.get("env", {})) <= {"NX_MCP_HOST"}, name


def test_the_catalog_server_is_told_it_runs_under_codex() -> None:
    assert _servers()["conexus/nexus-catalog"]["env"] == {"NX_MCP_HOST": "codex"}
