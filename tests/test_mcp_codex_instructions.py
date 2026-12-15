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


# the worst case: every notice state at once, each as long as the longest the code can write (the stranded redirect
# is 1.3 KB, the embedder advisory a few hundred bytes), delivered the way core.main and catalog.main deliver them
_WORST = """
import asyncio, json, types
from nexus import config
from nexus.mcp import _first_run, catalog, core

config.detect_stranded_install_default = lambda: types.SimpleNamespace(message="S" * 1300)
_first_run.embedder_startup_notice = lambda: "E" * 600

async def wire(server):
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await server.list_tools()]

for server in (core.mcp, catalog.mcp):
    _first_run.apply_stranded_notice(server)
    _first_run.apply_embedder_notice(server)
    _first_run.apply_setup_notice(server)
print(json.dumps({name: {"instructions": server._lowlevel_server.instructions, "tools": asyncio.run(wire(server))}
                  for name, server in (("nexus", core.mcp), ("nexus-catalog", catalog.mcp))}))
"""


def _worst(host: str | None, config_dir: Path) -> dict:
    return _serve(host, config_dir, _WORST)


def _serve(host: str | None, config_dir: Path, script: str = _SERVE) -> dict:
    """The nexus server's instructions and tools on a machine with no Nexus service, as a fresh process serves them."""
    env = {k: v for k, v in os.environ.items()
           if k != "NX_MCP_HOST" and not k.startswith(("NX_SERVICE", "NX_LOCAL", "NEXUS_"))}
    env.update({"NEXUS_CONFIG_DIR": str(config_dir), "HOME": str(config_dir)})
    if host:
        env["NX_MCP_HOST"] = host
    done = subprocess.run([sys.executable, "-c", script], env=env, cwd=ROOT, capture_output=True, text=True, timeout=240)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def codex_no_service(tmp_path_factory):
    return _serve("codex", tmp_path_factory.mktemp("no-service-codex"))


@pytest.fixture(scope="module")
def claude_no_service(tmp_path_factory):
    return _serve(None, tmp_path_factory.mktemp("no-service-claude"))


@pytest.fixture(scope="module")
def codex_worst(tmp_path_factory):
    return _worst("codex", tmp_path_factory.mktemp("worst-codex"))


@pytest.fixture(scope="module")
def claude_worst(tmp_path_factory):
    return _worst(None, tmp_path_factory.mktemp("worst-claude"))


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


@pytest.mark.expects_unresolvable_endpoint
def test_the_claude_server_writes_every_notice_state_into_its_instructions(claude_worst) -> None:
    # Non-vacuity: the worst case is real. On the Claude host the three notices are in the instructions, so the
    # same measure that passes the Codex server below fails this one.
    text = claude_worst["nexus"]["instructions"] or ""
    assert "STRANDED INSTALL" in text and "E" * 600 in text and "no usable service" in text
    over = sum(gate.tool_size("nexus", text, t).spec_bytes for t in claude_worst["nexus"]["tools"])
    assert over > gate.MAX_TOTAL_BYTES


def test_a_codex_server_in_the_worst_notice_state_carries_no_instructions_and_fits(codex_worst) -> None:
    """Codex repeats the instructions in every tool's spec and counts them; the notices must not ride them."""
    sizes: dict[str, list] = {}
    for server, state in codex_worst.items():
        assert not state["instructions"], f"{server} carries instructions under Codex: {len(state['instructions'])} B"
        sizes[server] = [gate.tool_size(server, state["instructions"] or "", t) for t in state["tools"]]
    assert len(sizes["nexus"]) >= 40 and len(sizes["nexus-catalog"]) == 10
    assert not [s.name for tools in sizes.values() for s in tools if s.collapsed or s.spec_bytes > gate.MAX_SPEC_BYTES]
    # the conexus plugin's three servers (sequential-thinking is about 2.2 KB) keep the room Context7 needs
    assert sum(s.spec_bytes for tools in sizes.values() for s in tools) < 60_000 - 2_500


def test_a_codex_server_with_a_stranded_install_says_so_in_the_status_tool_only(codex_worst) -> None:
    status = next(t for t in codex_worst["nexus"]["tools"] if t["name"] == "setup_status")
    assert _first_run.STRANDED_STATUS_POINTER in status["description"]
    # the pointer is short, and the description stays inside the 1,000 bytes Codex keeps of a tool description
    assert len(_first_run.STRANDED_STATUS_POINTER) < 200
    assert len(status["description"].encode()) <= gate.MAX_TOOL_DESCRIPTION_BYTES
    assert not any(_first_run.STRANDED_STATUS_POINTER in t["description"] for t in codex_worst["nexus"]["tools"]
                   if t["name"] != "setup_status")
    assert not any("STRANDED" in t["description"] for t in codex_worst["nexus-catalog"]["tools"])


class _Stranded:
    message = "pre-PG data from conexus 7.0.0; install conexus==8.4.0 then run nx upgrade"


@pytest.mark.parametrize(("host", "carried"), [("codex", True), (None, False)])
def test_the_status_answer_carries_the_stranded_notice_only_under_codex(monkeypatch, host, carried) -> None:
    monkeypatch.setattr("nexus.codex_doctor.find_codex", lambda: None)
    monkeypatch.setattr("nexus.config.detect_stranded_install_default", lambda: _Stranded())
    if host:
        monkeypatch.setenv("NX_MCP_HOST", host)
    else:
        monkeypatch.delenv("NX_MCP_HOST", raising=False)
    out = _first_run.codex_status_answer("No usable Nexus service was found.")
    assert out.startswith("No usable Nexus service was found.")
    assert (_Stranded.message in out) is carried


def test_the_status_answer_is_unchanged_when_nothing_is_stranded(monkeypatch) -> None:
    monkeypatch.setattr("nexus.codex_doctor.find_codex", lambda: None)
    monkeypatch.setattr("nexus.config.detect_stranded_install_default", lambda: None)
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    assert _first_run.codex_status_answer("Nothing is missing.") == "Nothing is missing."


def test_the_status_answer_under_codex_adds_the_codex_rows_and_elsewhere_adds_none(monkeypatch, tmp_path) -> None:
    """RDR-268 Step 4: Codex's version, the conexus hooks' trust and context7's login ride on setup_status under a Codex host."""
    from nexus import codex_doctor

    monkeypatch.setattr("nexus.config.detect_stranded_install_default", lambda: None)
    monkeypatch.setattr(codex_doctor, "find_codex", lambda: tmp_path / "codex")
    monkeypatch.setattr(codex_doctor, "check", lambda **_: [codex_doctor.Row("ok", "Codex 0.177.4 (floor 0.177.4)"),
                                                             codex_doctor.Row("warn", "Codex hooks: 5 untrusted (stop)")])
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    out = _first_run.codex_status_answer("Nothing is missing.")
    assert out.startswith("Nothing is missing.") and "[!] Codex hooks: 5 untrusted (stop)" in out
    monkeypatch.delenv("NX_MCP_HOST")
    assert _first_run.codex_status_answer("Nothing is missing.") == "Nothing is missing."
