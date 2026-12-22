# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v; scripts/codex/phase3_appserver.py
# class: U
"""The Codex harness never mints an install on the production install beacon (nexus-c6t9v).

The Phase 3 harness builds each child's environment from scratch with a fresh ``NEXUS_CONFIG_DIR``. To the install beacon a
fresh config dir is a new install, so every ``nx-mcp`` a harness run started pinged production: about 340 throwaway installs
between 2026-12-15 and 12-22 (T2 conexus/install-pings-harness-source-codex-phase3-2026-12-22). ``NX_NO_TELEMETRY=1`` is the
opt-out ``nexus.install_ping`` reads, and it has to reach the ``nx-mcp`` Codex starts, which only sees the keys the generated
``[mcp_servers.nexus]`` table lists.
"""
from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

import pytest

from nexus import install_ping

if os.name == "nt":  # the harness drives POSIX Codex homes
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_appserver as appserver  # noqa: E402
import phase3_ctx as ctxm  # noqa: E402
import phase3_mcp as mcp_mod  # noqa: E402


def _env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    return appserver.minimal_env(tmp_path / "home", tmp_path / "codex", "/usr/bin:/bin", extra)


def test_the_variable_name_is_the_one_the_install_beacon_reads() -> None:
    assert appserver.NO_TELEMETRY_ENV == install_ping.NO_TELEMETRY_ENV


def test_minimal_env_opts_out_of_the_install_beacon(tmp_path: Path) -> None:
    env = _env(tmp_path)
    assert env["NX_NO_TELEMETRY"] == "1"
    assert env["NEXUS_CONFIG_DIR"] == str(tmp_path / "home" / "nexus-config")  # the fresh dir that made it a new install


@pytest.mark.parametrize("override", ["0", "", "garbage"])
def test_extra_cannot_override_the_opt_out(tmp_path: Path, override: str) -> None:
    assert _env(tmp_path, {"NX_NO_TELEMETRY": override, "OTHER": "kept"})["NX_NO_TELEMETRY"] == "1"
    assert _env(tmp_path, {"OTHER": "kept"})["OTHER"] == "kept"


def test_the_opt_out_the_env_carries_disables_the_beacon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_NO_TELEMETRY", _env(tmp_path)["NX_NO_TELEMETRY"])
    status = install_ping.telemetry_status()
    assert status["enabled"] is False and status["source"].startswith("env NX_NO_TELEMETRY=")


def test_the_generated_server_table_forwards_the_opt_out(tmp_path: Path) -> None:
    """Codex starts nx-mcp with only the keys in ``[mcp_servers.nexus.env]``, so the opt-out has to be one of them."""
    cfg = ctxm.nexus_server_config(["/py", "/stub.py"], _env(tmp_path))
    assert tomllib.loads(cfg)["mcp_servers"]["nexus"]["env"]["NX_NO_TELEMETRY"] == "1"


def test_a_stdio_child_started_without_the_opt_out_gets_it(tmp_path: Path) -> None:
    out = tmp_path / "env.txt"
    script = f"import os, pathlib; pathlib.Path({str(out)!r}).write_text(os.environ['NX_NO_TELEMETRY'])"
    server = mcp_mod.McpStdio([sys.executable, "-c", script], {"PATH": os.environ.get("PATH", "")}, tmp_path)
    assert server.proc.wait(timeout=30) == 0
    assert out.read_text() == "1"
