# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 6 rewrite: each Nexus server entry of ``conexus/.mcp.json`` starts and answers over MCP.

The entry is not compared with a copy of itself. Claude Code substitutes ``${CLAUDE_PLUGIN_ROOT}`` in ``command`` and
``args``, spawns them without a shell, and speaks MCP over the pipes; this does the same for each entry, with the Nexus
CLI absent from the machine (its directory taken off ``PATH``, an empty tools root), so the two Nexus entries come up
as the launcher's stand-in. A wrong ``args`` list, a launcher the entry no longer reaches, or a server that does not
speak ``initialize`` and ``tools/list`` fails here.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = ROOT / "conexus"
ENTRIES: dict[str, dict] = json.loads((PLUGIN_ROOT / ".mcp.json").read_text(encoding="utf-8"))

#: What each Nexus server lists once started with the CLI absent: the stand-in's two setup tools for ``nexus``
#: (``nexus-catalog``'s stand-in offers none, so the notice is not given twice). sequential-thinking's own handshake
#: runs in tests/test_plugin_mcp_windows_launch.py.
EXPECTED_TOOLS = {
    "nexus": {"setup", "setup_status"},
    "nexus-catalog": set(),
}

#: A server that never answers must fail the test, not hang it.
DEADLINE_S = 90


def _rpc(proc: subprocess.Popen, message: dict) -> dict | None:
    """Send one message; for a request, read the reply line within DEADLINE_S or kill the server and fail. (The
    ``_rpc`` of test_plugin_mcp_windows_launch.py reads with no deadline, and killing uv alone does not end a read
    held open by the process uv started.)"""
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()
    if "id" not in message:
        return None
    line: list[str] = []
    stdout = proc.stdout
    reader = threading.Thread(target=lambda: line.append(stdout.readline()), daemon=True)
    reader.start()
    reader.join(DEADLINE_S)
    if reader.is_alive():
        proc.kill()
        pytest.fail(f"no reply to {message['method']} within {DEADLINE_S} s")
    assert line and line[0], "the server closed its output before it answered"
    return json.loads(line[0])


@pytest.fixture(autouse=True)
def _uv_is_present() -> None:
    if shutil.which("uv") is None:
        pytest.fail("uv is not available; the plugin's servers launch through it")


def _env_without_the_cli(tmp_path: Path) -> dict[str, str]:
    """The machine's environment, with every ``PATH`` directory that holds an ``nx-mcp`` dropped and an empty tools
    root, so the launcher cannot find the CLI and serves the stand-in on any developer machine."""
    uv_dir = tmp_path / "uvbin"  # uv is on PATH beside nx-mcp on many machines: link it alone into a directory of its own
    uv_dir.mkdir()
    uv = Path(shutil.which("uv") or "")
    try:
        (uv_dir / uv.name).symlink_to(uv)
    except OSError:  # no symlink right on Windows
        shutil.copy2(uv, uv_dir / uv.name)
    path = os.pathsep.join([
        str(uv_dir),
        *(d for d in os.environ.get("PATH", "").split(os.pathsep)
          if d and not (Path(d) / "nx-mcp").exists() and not (Path(d) / "nx-mcp.exe").exists()),
    ])
    tools, config, project = (tmp_path / n for n in ("tools", "config", "project"))
    for d in (tools, config, project):
        d.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in {"NX_SETUP_SCRIPT", "VIRTUAL_ENV", "PYTHONPATH"}}
    env.update(PATH=path, NX_TOOLS_DIR=str(tools), NEXUS_CONFIG_DIR=str(config), CLAUDE_PROJECT_DIR=str(project),
               NX_NO_TELEMETRY="1", NX_SETUP_OPEN_RECORD=str(tmp_path / "open.record"))
    assert shutil.which("nx-mcp", path=path) is None
    return env


def test_the_entry_census_is_the_two_nexus_servers_and_sequential_thinking() -> None:
    assert set(ENTRIES) == set(EXPECTED_TOOLS) | {"sequential-thinking"}


@pytest.mark.parametrize("server", sorted(EXPECTED_TOOLS))
def test_a_declared_server_entry_starts_and_answers_the_mcp_handshake(server: str, tmp_path: Path) -> None:
    entry = ENTRIES[server]
    assert entry.get("type", "stdio") == "stdio"
    argv = [entry["command"], *(a.replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN_ROOT)) for a in entry["args"])]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    proc = subprocess.Popen(
        argv, cwd=elsewhere, env=_env_without_the_cli(tmp_path), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8",
    )
    try:
        init = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "p6", "version": "0"}}})
        assert init and init["result"]["protocolVersion"] == "2025-06-18", init
        _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools is not None
        assert {t["name"] for t in tools["result"]["tools"]} == EXPECTED_TOOLS[server]
    finally:
        assert proc.stdin is not None
        proc.stdin.close()
        rc = proc.wait(timeout=60)
    stderr = proc.stderr.read() if proc.stderr else ""
    assert rc == 0, stderr
    assert stderr == ""  # Claude Code logs each stderr line of a stdio server as an error
