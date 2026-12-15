# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""scripts/claude-restart-sessions: a rollout's plugin update regenerates the opt-in generated agents.

The 8.8.0 shakedown found ~/.claude/agents/worktree-developer.md still composed from the 8.7.0 plugins, the third
release in a row: a rollout through this script updates the plugins and never runs ``nx upgrade``, the one path that
regenerated the agent. These tests run the script's own ``update_plugins`` against a fake ``claude`` and a fake ``nx``
on PATH that keep the agent file the way the real ``nx agents install`` does.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude-restart-sessions"

FAKE_CLAUDE = """#!{python}
import sys
open({calls!r}, "a").write("claude " + " ".join(sys.argv[1:]) + "\\n")
"""

# `nx agents install NAME --check` exits 1 when the file differs from what the plugins compose (here: CURRENT),
# 0 when it matches; `nx agents install NAME` writes it.
FAKE_NX = """#!{python}
import sys
from pathlib import Path
open({calls!r}, "a").write("nx " + " ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
dest = Path({agents!r}) / (args[2] + ".md")
if args[-1] == "--check":
    sys.exit(0 if dest.read_text() == "CURRENT" else 1)
dest.write_text("CURRENT")
print("wrote " + str(dest))
"""


@pytest.fixture
def crs(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_agents", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    agents = tmp_path / "agents"
    agents.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    for name, body in (("claude", FAKE_CLAUDE), ("nx", FAKE_NX)):
        exe = bin_dir / name
        exe.write_text(body.format(python=sys.executable, calls=str(calls), agents=str(agents)), encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(module, "CLAUDE", str(bin_dir / "claude"))
    monkeypatch.setattr(module, "nexus_plugins", lambda: ("conexus", "sn"))
    monkeypatch.setattr(module, "LOG", tmp_path / "restart.log")
    monkeypatch.setattr(module, "GENERATED_AGENTS_DIR", agents)
    module.test_paths = {"agents": agents, "calls": calls, "log": tmp_path / "restart.log"}
    return module


def _calls(crs) -> list[str]:
    path = crs.test_paths["calls"]
    return path.read_text().splitlines() if path.exists() else []


def test_a_plugin_update_regenerates_a_stale_worktree_developer_agent(crs):
    agent = crs.test_paths["agents"] / "worktree-developer.md"
    agent.write_text("composed from the previous release's plugins")
    crs.update_plugins()
    assert agent.read_text() == "CURRENT"
    calls = _calls(crs)
    # the agent is composed from the plugins, so it is refreshed after every plugin update, not before
    assert calls.index("nx agents install worktree-developer") > calls.index("claude plugin update sn")
    assert "agent worktree-developer: regenerated, exit 0" in crs.test_paths["log"].read_text()


def test_a_current_agent_is_checked_and_not_rewritten(crs):
    agent = crs.test_paths["agents"] / "worktree-developer.md"
    agent.write_text("CURRENT")
    crs.update_plugins()
    nx_calls = [c for c in _calls(crs) if c.startswith("nx ")]
    assert nx_calls == ["nx agents install worktree-developer --check"]
    assert "agent worktree-developer: current" in crs.test_paths["log"].read_text()


def test_an_agent_never_installed_stays_absent(crs):
    crs.update_plugins()
    assert not (crs.test_paths["agents"] / "worktree-developer.md").exists()
    assert not [c for c in _calls(crs) if c.startswith("nx ")]


def test_an_nx_that_cannot_run_is_logged_and_the_roll_goes_on(crs, monkeypatch):
    (crs.test_paths["agents"] / "worktree-developer.md").write_text("old")
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(crs, "CLAUDE", sys.executable)   # the plugin commands still run; nx is not on PATH
    crs.update_plugins()
    assert "agent worktree-developer: could not refresh" in crs.test_paths["log"].read_text()
