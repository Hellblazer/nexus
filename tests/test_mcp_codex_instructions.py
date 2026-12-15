# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24; src/nexus/mcp/_first_run.py, src/nexus/mcp/codex_profile.py
# class: U
"""What a Codex user's model is shown for the nexus server: no repeated notice, no Claude-only wording (RDR-268).

Codex copies a server's ``instructions`` into the namespace description of each of its tools, and counts that copy in
each tool's spec against the 64,000-byte agent-plugin budget (``mcp_tool_exposure.rs``, ``handlers/mcp.rs`` at
rust-v0.177.4). The first state of every new user is a machine with no Nexus service, where the server writes a setup
notice into its instructions: 45 tools carrying an 800-byte notice take the nexus server alone past the budget. The
install gate (``scripts/codex/install_gate.py``) found that against a real Codex; these tests hold it without one.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from nexus.mcp import _first_run, codex_profile, setup_tools

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import install_gate as gate  # noqa: E402

_SERVE = """
import asyncio, json
from nexus.mcp import _first_run, core

async def tools():
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await core.mcp.list_tools()]

# what core.main does before it serves
_first_run.apply_embedder_notice(core.mcp)
_first_run.apply_setup_notice(core.mcp)
print(json.dumps({"instructions": core.mcp._lowlevel_server.instructions, "tools": asyncio.run(tools())}))
"""


def _serve(host: str | None, config_dir: Path) -> dict:
    """The nexus server's instructions and tools on a machine with no Nexus service, as a fresh process serves them."""
    env = {k: v for k, v in os.environ.items()
           if k != "NX_MCP_HOST" and not k.startswith(("NX_SERVICE", "NX_LOCAL", "NEXUS_"))}
    env.update({"NEXUS_CONFIG_DIR": str(config_dir), "HOME": str(config_dir)})
    if host:
        env["NX_MCP_HOST"] = host
    done = subprocess.run([sys.executable, "-c", _SERVE], env=env, cwd=ROOT, capture_output=True, text=True, timeout=240)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def codex_no_service(tmp_path_factory):
    return _serve("codex", tmp_path_factory.mktemp("no-service-codex"))


@pytest.fixture(scope="module")
def claude_no_service(tmp_path_factory):
    return _serve(None, tmp_path_factory.mktemp("no-service-claude"))


# the Claude server on a machine with no Nexus service constructs ServiceEndpointUnresolvableError on purpose, to write its notice
@pytest.mark.expects_unresolvable_endpoint
def test_the_claude_server_with_no_service_says_so_in_its_instructions(claude_no_service) -> None:
    # Non-vacuity: the state under test is real, and the notice is what the Codex server must leave out.
    assert "no usable service" in (claude_no_service["instructions"] or "")


def test_a_codex_server_with_no_service_puts_no_notice_in_its_instructions(codex_no_service) -> None:
    assert not codex_no_service["instructions"]


def test_a_codex_server_with_no_service_still_fits_the_agent_plugin_budget(codex_no_service) -> None:
    sizes = [gate.tool_size("nexus", codex_no_service["instructions"] or "", t) for t in codex_no_service["tools"]]
    assert len(sizes) >= 40
    assert not [s.name for s in sizes if s.collapsed or s.spec_bytes > gate.MAX_SPEC_BYTES]
    # the same measure rejects the unfixed server: every spec carries a notice of the size the Claude server writes
    unfixed = sum(gate.tool_size("nexus", "x" * 800, t).spec_bytes for t in codex_no_service["tools"])
    assert unfixed > gate.MAX_TOTAL_BYTES
    assert sum(s.spec_bytes for s in sizes) < gate.MAX_TOTAL_BYTES - 12_000  # room for the catalog and sequential-thinking


@pytest.mark.parametrize("notice", ["apply_embedder_notice", "apply_setup_notice"])
def test_the_notices_that_ride_instructions_are_left_out_only_under_codex(monkeypatch, notice) -> None:
    server = types.SimpleNamespace(_lowlevel_server=types.SimpleNamespace(instructions=None))
    monkeypatch.setattr(_first_run, "embedder_startup_notice", lambda: "embedder notice")
    monkeypatch.setattr("nexus.mcp.setup_tools.no_service_notice", lambda: "setup notice")
    monkeypatch.delenv("NX_MCP_HOST", raising=False)
    assert getattr(_first_run, notice)(server) is True
    assert server._lowlevel_server.instructions
    server._lowlevel_server.instructions = None
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    assert getattr(_first_run, notice)(server) is False
    assert server._lowlevel_server.instructions is None


def test_codex_tool_descriptions_name_no_claude_slash_command_or_hook(codex_no_service) -> None:
    text = "\n".join(f"{t['name']}: {t['description']}" for t in codex_no_service["tools"])
    assert "/conexus:" not in text and "SessionStart" not in text
    # the replacements still tell the user how to start setup
    assert "conexus:setup skill" in text
    # non-vacuity: the wording is in the sources the Claude host serves unchanged
    assert "/conexus:setup" in setup_tools.SETUP_DESCRIPTION and "/conexus:setup" in setup_tools.SETUP_STATUS_DESCRIPTION


def test_the_text_rules_change_only_what_they_name() -> None:
    assert codex_profile.codex_text("Run /conexus:setup now.") == "Run the conexus:setup skill now."
    assert codex_profile.codex_text("Unrelated text") == "Unrelated text"
