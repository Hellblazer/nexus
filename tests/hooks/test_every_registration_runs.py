# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-2jomg.7; conexus/hooks/hooks.json
# class: U
"""Every command registration in ``hooks.json`` starts and ends well on a machine that has the plugin and nothing else.

Each registration is run as registered (the real ``uv`` argv, the plugin root substituted, a payload of the shape Claude
Code sends, the entry's own ``timeout`` plus 30 s as the process limit, so a slow hook is not caught here) on a box with no Nexus CLI: an entry whose script is gone, whose
interpreter floor is not met, or whose launcher breaks without the CLI shows up here as a non-zero exit, a traceback or
a stdout Claude Code cannot read. A registration that fails to start never blocks a prompt or a tool call by its own
exit code 2, so exit 0 and a quiet benign verdict are the claim.

The release battery's plugin behaviour leg (``tests/e2e/lib/plugin_behaviour.py``) judges what each hook prints for a
user; this file is the in-suite floor under it, and the shared place the wiring tests of other hooks draw their entries
from (``tests/hooks/_registered.py``).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.hooks._registered import Box, Registration, registrations

#: The value of the event's matcher field (a start source, a tool, an end reason, an agent type) tried in order; the first
#: one the registration's matcher selects is the one the run uses.
_CANDIDATES: dict[str, tuple[str, ...]] = {
    "SessionStart": ("startup", "compact", "resume", "clear"),
    "SessionEnd": ("clear", "logout"),
    "PreCompact": ("manual", "auto"),
    "PostCompact": ("manual", "auto"),
    "PreToolUse": ("Bash", "Edit", "mcp__plugin_conexus_nexus__search"),
    "SubagentStop": ("developer",),
}

_PAYLOADS: dict[str, dict] = {
    "SessionStart": {"hook_event_name": "SessionStart"},
    "SessionEnd": {"hook_event_name": "SessionEnd"},
    "PreCompact": {"hook_event_name": "PreCompact", "trigger": "manual"},
    "PostCompact": {"hook_event_name": "PostCompact", "trigger": "manual", "compact_summary": "summary"},
    "UserPromptSubmit": {"hook_event_name": "UserPromptSubmit", "prompt": "hello"},
    "SubagentStop": {"hook_event_name": "SubagentStop", "stop_hook_active": False, "agent_type": "developer", "agent_id": "reg-agent"},
    "Stop": {"hook_event_name": "Stop", "stop_hook_active": False, "last_assistant_message": "Done.", "background_tasks": []},
}


def _value_for(reg: Registration) -> str:
    for candidate in _CANDIDATES.get(reg.event, ("",)):
        if reg.matcher in ("", "*") or re.fullmatch(reg.matcher, candidate):
            return candidate
    raise AssertionError(f"no candidate value for {reg.label}: matcher {reg.matcher!r} selects none of {_CANDIDATES.get(reg.event)}")


def _payload(reg: Registration, value: str) -> dict:
    base = dict(_PAYLOADS[reg.event]) if reg.event in _PAYLOADS else {"hook_event_name": reg.event}
    base["session_id"] = "registration-test"
    if reg.event == "SessionStart":
        base["source"] = value
    elif reg.event == "SessionEnd":
        base["reason"] = value
    elif reg.event == "PreToolUse":
        base["tool_name"] = value
        base["tool_input"] = {"command": "ls"} if value == "Bash" else {"file_path": "x.txt", "content": "x"}
    return base


_REGS = registrations()


def test_the_walk_finds_the_registrations() -> None:
    """Non-vacuity: the sweep below runs every command entry, so a file the walk stopped reading cannot pass it empty."""
    events = {r.event for r in _REGS}
    assert len(_REGS) >= 20, [r.label for r in _REGS]
    assert {"SessionStart", "SessionEnd", "PreToolUse", "UserPromptSubmit", "PreCompact", "PostCompact", "Stop", "SubagentStop"} <= events, events


@pytest.mark.parametrize("reg", _REGS, ids=lambda r: r.label)
def test_every_registration_runs_quietly_on_a_machine_with_no_cli(reg: Registration, tmp_path: Path) -> None:
    box = Box(tmp_path)
    proc = box.run(reg.hook, _payload(reg, _value_for(reg)))
    assert proc.returncode == 0, (reg.label, proc.returncode, proc.stderr)
    for bad in ("Traceback", "ImportError", "requires Python 3.12"):
        assert bad not in proc.stderr, (reg.label, proc.stderr)
    # SessionStart and UserPromptSubmit stdout is plain text or JSON; every other event reads JSON or nothing, and a stdout
    # Claude Code cannot read is as bad as a crash.
    if proc.stdout.strip() and (reg.event not in ("SessionStart", "UserPromptSubmit") or proc.stdout.lstrip().startswith("{")):
        out = json.loads(proc.stdout)
        decision = (out.get("hookSpecificOutput") or {}).get("permissionDecision") or out.get("decision")
        assert decision not in ("deny", "block"), (reg.label, "denied a benign payload", proc.stdout)
