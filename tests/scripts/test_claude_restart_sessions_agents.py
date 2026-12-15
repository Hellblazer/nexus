# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""scripts/claude-restart-sessions: a rollout's plugin update is followed by `nx upgrade --client-steps`.

The 8.8.0 shakedown found ~/.claude/agents/worktree-developer.md still composed from the 8.7.0 plugins, the third
release in a row: a rollout through this script updates the plugins and never runs `nx upgrade`, the one path that
regenerated the agent, refreshed the git hooks in registered repos, installed the beads PRIME file and checked for a
retired plugin. Plain `nx upgrade` can install the engine, run data steps and restart the storage service, so the
script runs the mode that does none of that. These tests run the script's own `update_plugins` against a fake
`claude` and a fake `nx` on PATH that record every call.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude-restart-sessions"

FAKE_CLAUDE = """#!{python}
import sys
open({calls!r}, "a").write("claude " + " ".join(sys.argv[1:]) + "\\n")
"""

FAKE_NX = """#!{python}
import sys
import os
open({calls!r}, "a").write("nx " + " ".join(sys.argv[1:]) + "\\n")
open({calls!r} + ".env", "a").write(repr(sorted(k for k in os.environ if k in ("NX_IDENTITY_TOKEN", "CLAUDE_CODE_SESSION_ID", "KEEP_ME"))) + "\\n")
print("Summary: 4 step(s) in 0.1 s")
"""


@pytest.fixture
def crs(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_agents", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    for name, body in (("claude", FAKE_CLAUDE), ("nx", FAKE_NX)):
        exe = bin_dir / name
        exe.write_text(body.format(python=sys.executable, calls=str(calls)), encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setenv("NX_RESTART_NX", str(bin_dir / "nx"))   # the script's own nx resolution, pinned to the fake
    monkeypatch.setattr(module, "CLAUDE", str(bin_dir / "claude"))
    monkeypatch.setattr(module, "nexus_plugins", lambda: ("conexus", "sn"))
    monkeypatch.setattr(module, "LOG", tmp_path / "restart.log")
    module.test_paths = {"calls": calls, "log": tmp_path / "restart.log", "bin": bin_dir}
    return module


def _calls(crs) -> list[str]:
    path = crs.test_paths["calls"]
    return path.read_text().splitlines() if path.exists() else []


def _log(crs) -> str:
    return crs.test_paths["log"].read_text()


def test_a_plugin_update_is_followed_by_the_client_steps_once(crs):
    crs.update_plugins()
    calls = _calls(crs)
    assert calls == [
        "claude plugin marketplace update",
        "claude plugin update conexus",
        "claude plugin update sn",
        "nx upgrade --client-steps",
    ]
    assert "client steps (nx upgrade --client-steps): done, exit 0" in _log(crs)


def test_the_script_never_runs_a_plain_nx_upgrade(crs):
    """Plain `nx upgrade` can install the engine, run data rungs and restart the storage service."""
    crs.update_plugins()
    for call in _calls(crs):
        if call.startswith("nx "):
            assert call == "nx upgrade --client-steps", call
    # and no code path in the script names `upgrade` in an nx command list without the flag
    text = SCRIPT.read_text(encoding="utf-8")
    cmd_lists = re.findall(r'\[_nx_binary\(\)[^\]]*"upgrade"[^\]]*\]', text)
    assert cmd_lists, "the script no longer runs nx upgrade at all"
    assert all('"--client-steps"' in c for c in cmd_lists), cmd_lists


def test_no_other_nx_subcommand_is_run_for_the_agents_any_more(crs):
    crs.update_plugins()
    assert not [c for c in _calls(crs) if c.startswith("nx agents")]


def test_an_nx_that_cannot_run_is_logged_and_the_roll_goes_on(crs, monkeypatch):
    monkeypatch.setenv("NX_RESTART_NX", str(crs.test_paths["bin"] / "no-such-nx"))
    crs.update_plugins()
    assert "client steps: could not run `nx upgrade --client-steps`" in _log(crs)


def test_a_failed_run_is_logged_with_its_exit_code_and_the_roll_goes_on(crs):
    fake = crs.test_paths["bin"] / "nx"
    fake.write_text(f"#!{sys.executable}\nimport sys\nprint('Error: no such option: --client-steps')\nsys.exit(2)\n")
    crs.update_plugins()
    assert "client steps (nx upgrade --client-steps): failed, exit 2" in _log(crs)
    assert "no such option: --client-steps" in _log(crs)


def test_a_hung_nx_times_out_and_the_roll_goes_on(crs, monkeypatch):
    fake = crs.test_paths["bin"] / "nx"
    fake.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    monkeypatch.setattr(crs, "CLIENT_STEPS_TIMEOUT_S", 0.5)
    crs.update_plugins()
    assert "client steps: could not run `nx upgrade --client-steps`" in _log(crs)
    assert "timed out" in _log(crs)


def test_the_session_identity_is_not_passed_to_nx(crs, monkeypatch):
    """The script has no identity of its own: the token and the launching session's id are stripped, as for every
    other nx call in the script. Other variables go through."""
    monkeypatch.setenv("NX_IDENTITY_TOKEN", "secret-token")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "a-session")
    monkeypatch.setenv("KEEP_ME", "1")
    crs.update_plugins()
    seen = Path(str(crs.test_paths["calls"]) + ".env").read_text().splitlines()
    assert seen == ["['KEEP_ME']"], seen


def test_an_nx_that_cannot_even_be_resolved_is_logged_and_the_roll_goes_on(crs, monkeypatch):
    def broken() -> str:
        raise OSError("no home directory")

    monkeypatch.setattr(crs, "_nx_binary", broken)
    crs.update_plugins()
    assert "client steps: could not run `nx upgrade --client-steps` (no home directory)" in _log(crs)
