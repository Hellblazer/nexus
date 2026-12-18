# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hook-timeout:breaker check's session: its model may call only the hook's tool, and a read nothing explains still fails."""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

import pytest

if os.name == "nt":  # the harness drives POSIX Codex homes
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_engine as engine_mod  # noqa: E402
import phase3_runs_hook as hook  # noqa: E402
from phase3_ctx import nexus_server_config  # noqa: E402


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_breaker_session_config_enables_only_the_hook_tool() -> None:
    config = tomllib.loads(hook.breaker_server_config(["nx-mcp-codex"], {"NX_MCP_HOST": "127.0.0.1"}))
    server = config["mcp_servers"]["nexus"]
    assert server["enabled_tools"] == ["mailbox_peek"] == list(hook.BREAKER_ENABLED_TOOLS)
    assert server["env"] == {"NX_MCP_HOST": "127.0.0.1"} and server["command"] == "nx-mcp-codex"


def test_a_server_config_without_a_restriction_enables_every_tool() -> None:
    server = tomllib.loads(nexus_server_config(["nx-mcp-codex"], {}))["mcp_servers"]["nexus"]
    assert "enabled_tools" not in server


def test_an_unexplained_read_in_the_restricted_breaker_session_is_still_counted() -> None:
    """No model tool call explains it, so it is the hook's: the restriction excuses nothing, and the check counts it as a late attempt."""
    clock = _Clock()
    with engine_mod.StubIdentityEngine(life_s=3600, clock=clock) as engine:
        clock.now = 1.0
        engine.handle("POST", "/v1/tuples/rd", None, {})  # a read with no model call behind it
        assert hook.stray_after(engine, 0.5, 2.0, ()) == 1
        assert hook.stray_after(engine, 0.5, 2.0, ()) == len(hook.stray_split(engine, 0.5, 2.0, ()).hook)
