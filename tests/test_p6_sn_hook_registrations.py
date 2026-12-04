# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 6 rewrite: every hook registration of the sn plugin is run as Claude Code runs it.

``sn/hooks/hooks.json`` is the contract with Claude Code: for each event it names a command and args, with
``${CLAUDE_PLUGIN_ROOT}`` expanded. This runs each registration that way (the plugin copied to a temp directory, a
minimal payload on stdin, a ``bash`` on ``PATH`` that records and fails if anything starts it) and checks what the event
is for: the SessionStart entry brings the sn section into the session, the permission entries allow an sn tool, and
none of them crashes, spawns bash, or names a script that is not there.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SN_DIR = REPO_ROOT / "sn"
HOOKS = json.loads((SN_DIR / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
SECTION = (SN_DIR / "hooks" / "scripts" / "session-start-section.md").read_text(encoding="utf-8")

#: Registration timeouts are 5 s in the manifest; a cold uv start on a CI box can exceed that, so the run allows more.
RUN_TIMEOUT_S = 60

PAYLOADS = {
    "SessionStart": {"hook_event_name": "SessionStart", "source": "startup", "session_id": "p6-sn"},
    "SubagentStart": {"hook_event_name": "SubagentStart", "agent_type": "general-purpose", "session_id": "p6-sn"},
    "PreToolUse": {"hook_event_name": "PreToolUse", "tool_name": "mcp__plugin_sn_context7__query-docs", "session_id": "p6-sn"},
    "PermissionRequest": {"hook_event_name": "PermissionRequest", "tool_name": "mcp__plugin_sn_context7__query-docs",
                          "session_id": "p6-sn"},
}


def _registrations() -> list[tuple[str, str, dict]]:
    return [(event, entry.get("matcher", ""), hook) for event, entries in HOOKS.items()
            for entry in entries for hook in entry["hooks"]]


def _uv() -> str:
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        pytest.fail("uv is not available; sn hooks launch through it")
    return uv


def test_the_registration_census_covers_the_four_events() -> None:
    regs = _registrations()
    assert {e for e, _, _ in regs} == set(PAYLOADS)
    assert len(regs) == 4


@pytest.mark.skipif(sys.platform == "win32", reason="the bash trip-wire is a POSIX script")
@pytest.mark.parametrize(("event", "matcher", "hook"), _registrations(), ids=lambda v: v if isinstance(v, str) else "")
def test_a_registration_runs_as_claude_code_runs_it_and_does_what_its_event_is_for(
    event: str, matcher: str, hook: dict, tmp_path: Path,
) -> None:
    plugin = tmp_path / "plugin"
    shutil.copytree(SN_DIR, plugin, ignore=shutil.ignore_patterns("__pycache__"))
    trip = tmp_path / "trip"
    trip.mkdir()
    marker = tmp_path / "bash-was-started"
    shim = trip / "bash"
    shim.write_text(f"#!/bin/sh\necho started > '{marker}'\nexit 97\n", encoding="utf-8")
    shim.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in {"VIRTUAL_ENV", "UV_PYTHON", "PYTHONPATH"}}
    env.update(PATH=os.pathsep.join([str(trip), os.environ.get("PATH", "")]), CLAUDE_PLUGIN_ROOT=str(plugin))

    command = _uv() if hook["command"] == "uv" else hook["command"]
    argv = [command, *(a.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin)) for a in hook.get("args", []))]
    script = Path(argv[-1])
    assert script.is_file(), f"{event} names {hook['args'][-1]}, which is not in the plugin"
    done = subprocess.run(
        argv, input=json.dumps({**PAYLOADS[event], "cwd": str(project)}), cwd=project, env=env,
        capture_output=True, text=True, timeout=RUN_TIMEOUT_S, check=False,
    )
    assert not marker.exists(), f"{event} started bash"
    assert done.returncode == 0, (event, done.stderr)
    assert "Traceback" not in done.stderr, (event, done.stderr)
    if event == "SessionStart":
        assert SECTION.strip() and done.stdout == SECTION, "the sn section did not reach the session"
    elif event in {"PreToolUse", "PermissionRequest"}:
        out = json.loads(done.stdout)["hookSpecificOutput"]
        decision = out["permissionDecision"] if event == "PreToolUse" else out["decision"]["behavior"]
        assert decision == "allow", out
