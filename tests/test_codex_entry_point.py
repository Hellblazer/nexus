# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; src/nexus/codex_mcp.py, the nx-mcp-codex console script
"""``nx-mcp-codex`` is the command Codex starts for the nexus server (RDR-268).

It replaces a uv-run launcher: no uv, no PEP 723 fetch, no version gate of its own. A wheel without the entry point
cannot start, which is the capability check the launcher's version floor tried to be. Codex binds identities from
``_meta.threadId``, so the entry point leaves ``NX_SESSION_ID`` unset.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import tomllib
import types
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from nexus import codex_mcp
from nexus.mcp import identity_lease

ROOT = Path(__file__).resolve().parents[1]
DEADLINE_S = 120


def test_the_wheel_declares_the_console_script() -> None:
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts["nx-mcp-codex"] == "nexus.codex_mcp:main"
    assert scripts["nx-mcp"] == "nexus.mcp.core:main"  # the Claude server is untouched


def test_the_entry_point_sets_the_codex_host_and_clears_every_session_variable_before_the_server_loads(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def serve() -> None:
        seen["env"] = {k: os.environ.get(k) for k in ("NX_MCP_HOST", "NX_SESSION_ID", "NX_T1_SESSION", "NX_T1_SESSION_ID")}

    # The profile is chosen when nexus.mcp.core is imported, so the environment must be final by then.
    monkeypatch.setitem(sys.modules, "nexus.mcp.core", types.SimpleNamespace(main=lambda: (seen.setdefault("loaded_with", os.environ.get("NX_MCP_HOST")), serve())))
    monkeypatch.setenv("NX_MCP_HOST", "claude")
    for name in ("NX_SESSION_ID", "NX_T1_SESSION", "NX_T1_SESSION_ID"):
        monkeypatch.setenv(name, "a-session-of-another-host")
    codex_mcp.main()
    assert seen["env"] == {"NX_MCP_HOST": "codex", "NX_SESSION_ID": None, "NX_T1_SESSION": None, "NX_T1_SESSION_ID": None}
    assert seen["loaded_with"] == "codex"


def test_a_server_started_through_the_entry_point_serves_the_codex_profile(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in {"NX_MCP_HOST", "NX_SESSION_ID"}}
    env.update(NX_SESSION_ID="11111111-2222-4333-8444-555555555555", NX_NO_TELEMETRY="1", NX_IDENTITY_LEASE="0",
               NEXUS_CONFIG_DIR=str(tmp_path / "config"))
    proc = subprocess.Popen([sys.executable, "-c", "from nexus.codex_mcp import main; main()"], cwd=tmp_path, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

    def rpc(message: dict) -> dict | None:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        if "id" not in message:
            return None
        line: list[str] = []
        reader = threading.Thread(target=lambda: line.append(proc.stdout.readline()), daemon=True)
        reader.start()
        reader.join(DEADLINE_S)
        if reader.is_alive():
            proc.kill()
            pytest.fail(f"no reply to {message['method']} within {DEADLINE_S} s")
        assert line and line[0]
        return json.loads(line[0])

    try:
        init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "codex-test", "version": "0"}}})
        assert init and "result" in init
        rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    finally:
        proc.kill()
        proc.wait(timeout=30)
    names = {t["name"] for t in listed["result"]["tools"]}
    assert "nx_answer" in names and len(names) > 30
    assert not names & {"hook_auto_approve", "hook_subagent_start", "daemon_uninstall", "plan_save"}  # the Codex profile


_PROBE = """
import os
os.environ["NX_MCP_HOST"] = "codex"
from nexus.mcp import core
from nexus.mcp.core import main as serve

@core.mcp.tool()
def where_nx_answer_runs() -> str:
    \"\"\"The project and its alias as nx_answer reads them.\"\"\"
    import json
    return json.dumps([core._nx_answer_session_project(), list(core._nx_answer_session_project_aliases())])

serve()
"""


def _call(proc: subprocess.Popen, ident: int, meta: dict) -> list:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": {
        "name": "where_nx_answer_runs", "arguments": {}, "_meta": meta}}) + "\n")
    proc.stdin.flush()
    line: list[str] = []
    reader = threading.Thread(target=lambda: line.append(proc.stdout.readline()), daemon=True)
    reader.start()
    reader.join(DEADLINE_S)
    if reader.is_alive():
        proc.kill()
        pytest.fail(f"no reply to tools/call within {DEADLINE_S} s")
    reply = json.loads(line[0])
    assert "error" not in reply and not reply["result"].get("isError"), reply
    return json.loads(reply["result"]["content"][0]["text"])


def test_a_codex_server_resolves_the_project_from_the_threads_workspace_not_its_own_directory(tmp_path: Path) -> None:
    """The entry point installs the client-workspace middleware: a tools/call that carries the thread id and the turn
    metadata's workspaces is served with the thread's repository as its project; a later call of the same thread without
    them keeps it; a call of no thread falls back to the server's directory."""
    repo = tmp_path / "the-threads-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    elsewhere = tmp_path / "plugin-dir"
    elsewhere.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in {"NX_MCP_HOST", "NX_SESSION_ID"}}
    env.update(NX_NO_TELEMETRY="1", NX_IDENTITY_LEASE="0", NEXUS_CONFIG_DIR=str(tmp_path / "config"))
    proc = subprocess.Popen([sys.executable, "-c", _PROBE], cwd=elsewhere, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    thread = "019e0000-0001-7000-8000-000000000001"
    turn = {"x-codex-turn-metadata": {"workspaces": {str(repo): {}}}}
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "codex-test", "version": "0"}}}) + "\n")
        proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["result"]
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        with_workspace = _call(proc, 2, {"threadId": thread, "sessionId": thread, **turn})
        remembered = _call(proc, 3, {"threadId": thread, "sessionId": thread})
        no_thread = _call(proc, 4, {})
    finally:
        proc.kill()
        proc.wait(timeout=30)
    assert with_workspace[0] == "the-threads-repo", with_workspace
    assert remembered[0] == "the-threads-repo", "a call that arrives before the metadata keeps the thread's last root"
    assert no_thread[0] == "plugin-dir", "a call of no thread is served from the server's own directory"


def test_a_codex_server_without_a_session_id_starts_no_process_lease_and_logs_no_fault(monkeypatch) -> None:
    """Thread identities bind from _meta.threadId; the process-level lease has nothing to bind and says nothing."""
    monkeypatch.setattr(identity_lease, "_LEASE", None)
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    monkeypatch.delenv("NX_SESSION_ID", raising=False)
    monkeypatch.delenv("NX_IDENTITY_TOKEN", raising=False)
    monkeypatch.delenv("NX_IDENTITY_LEASE", raising=False)
    monkeypatch.delenv("NX_IDENTITY_BIND", raising=False)
    with capture_logs() as logs:
        assert identity_lease.start() is None
    assert not [entry for entry in logs if entry["log_level"] in {"warning", "error"}], logs


def test_a_non_codex_host_with_a_bad_session_id_still_logs_the_fault(monkeypatch) -> None:
    monkeypatch.setattr(identity_lease, "_LEASE", None)
    monkeypatch.setenv("NX_MCP_HOST", "other")
    monkeypatch.setenv("NX_SESSION_ID", "not-a-uuid")
    monkeypatch.delenv("NX_IDENTITY_TOKEN", raising=False)
    monkeypatch.delenv("NX_IDENTITY_LEASE", raising=False)
    monkeypatch.delenv("NX_IDENTITY_BIND", raising=False)
    with capture_logs() as logs:
        assert identity_lease.start() is None
    assert [entry["event"] for entry in logs if entry["log_level"] == "warning"] == ["identity_invalid_mcp_session"]


@pytest.mark.parametrize("ephemeral", [False, True])
def test_a_dispatched_claude_child_does_not_inherit_the_codex_host(monkeypatch, ephemeral: bool) -> None:
    """nx_answer's plan steps run ``claude -p``, whose own nx-mcp would otherwise take the Codex tool profile from the
    parent's environment and lose tools. The server needs ``NX_MCP_HOST`` for its whole life, so the child's env drops it."""
    from nexus.operators.dispatch import _build_dispatch_env  # noqa: PLC0415 — heavy module, only this test needs it

    monkeypatch.setenv("NX_MCP_HOST", "codex")
    assert os.environ["NX_MCP_HOST"] == "codex"  # non-vacuity: the variable is in the parent
    assert "NX_MCP_HOST" not in _build_dispatch_env(ephemeral=ephemeral)


def test_the_shared_child_env_helper_drops_only_the_codex_host() -> None:
    """Every claude launch site goes through apply_harness_oauth_grant, so the strip lives there; another host label
    (NX_MCP_HOST is open to any host) stays for the child."""
    from nexus.claude_child_env import apply_harness_oauth_grant  # noqa: PLC0415

    assert "NX_MCP_HOST" not in apply_harness_oauth_grant({"NX_MCP_HOST": "codex", "PATH": "/bin"})
    assert "NX_MCP_HOST" not in apply_harness_oauth_grant({"NX_MCP_HOST": " Codex "})
    assert apply_harness_oauth_grant({"NX_MCP_HOST": "claude-desktop"})["NX_MCP_HOST"] == "claude-desktop"
    assert apply_harness_oauth_grant({"PATH": "/bin"}) == {"PATH": "/bin"}


def _mcp_scripts() -> list[str]:
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    return sorted(name for name in scripts if name.startswith("nx-mcp"))


def test_every_mcp_console_script_is_known_to_the_process_census_the_doctor_probe_and_the_sibling_scan() -> None:
    """A new MCP entry point missing from these three lists is left running after an upgrade (``_classify``), unprobed by
    ``nx doctor`` and invisible to the T1 handoff scan. nx-mcp-codex was added without them (review, nexus-hxa24)."""
    from nexus import health, session, upgrade_finish  # noqa: PLC0415

    names = _mcp_scripts()
    assert "nx-mcp-codex" in names and len(names) >= 3, names  # the census sees every server, or it passes on nothing
    probed = {binary for binary, _ in health._MCP_ENTRY_POINTS}
    for name in names:
        assert upgrade_finish._classify(f"/home/u/.local/bin/{name}") == "mcp-host", name
        assert upgrade_finish._classify(f"/usr/bin/python3 /home/u/.local/bin/{name}") == "mcp-host", name
        assert name in probed, name
        assert name in session._MCP_SIBLING_COMMANDS, name
    assert dict(health._MCP_ENTRY_POINTS)["nx-mcp-codex"] == "nexus"  # it serves the nexus server under the same name
