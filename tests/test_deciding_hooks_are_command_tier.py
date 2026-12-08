# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""A hook that returns a VERDICT must be wired on the command tier (nexus-17i1n).

An ``mcp_tool`` hook cannot decide anything. Claude Code's hooks guide
names four hook types that carry a decision -- ``prompt``, ``agent``,
``command`` and ``http`` -- and ``mcp_tool`` is not among them; the only
posture it states for ``mcp_tool`` is "non-blocking error", and its
output is read for context, never for a verdict.

RDR-215 bead nexus-q02nx.21 rewired 21 ``hooks.json`` entries across the
two tiers and moved three verdict-returning hooks to ``mcp_tool`` with
everything else. conexus 7.55.0 shipped with all three inert. Measured
2026-09-20 on CLI 2.1.278 against that pin: a ``bd close`` naming a bead
with NO review-completed marker reached ``bd`` and closed it, while the
identical payload handed to the hook's ``run()`` returned a
correct, fully-worded deny. (That bd-close gate was deleted at cleanup step
A2, nexus-0r1uz; ``auto_approve`` is the deciding hook left.) Every part was individually right -- the
logic, the T1 marker store, the matcher, the registration -- and the gate
still did nothing, because the tier it was wired on discards verdicts.

Nothing caught it, and the reason is worth stating: a hook that declines
to speak and a hook whose verdict is thrown away produce the same
observable, which is nothing at all. Every existing test drove ``run()``
and asserted the envelope, which was correct and stayed correct
throughout. The untested proposition was that the wire carries it.

So these tests are about the WIRE, and deliberately not about the
envelope. They read the real ``conexus/hooks/hooks.json`` rather than a
fixture, because the shipped file is the artifact that was wrong.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._hook_wiring import command_verb
from nexus._hook_runtime.entry import VERB_TABLE
from nexus.mcp.hooks import DECIDING_HOOKS, HOOK_TOOLS

_REPO_ROOT = Path(__file__).resolve().parents[1]
_HOOKS_JSON = _REPO_ROOT / "conexus" / "hooks" / "hooks.json"


def _entries() -> list[tuple[str, str, dict]]:
    """Every hook entry in the shipped hooks.json, as (event, matcher, hook)."""
    data = json.loads(_HOOKS_JSON.read_text())
    out: list[tuple[str, str, dict]] = []
    for event, groups in data.get("hooks", {}).items():
        for group in groups:
            for hook in group.get("hooks", []):
                out.append((event, group.get("matcher", ""), hook))
    return out


@pytest.mark.parametrize("hook_name", sorted(DECIDING_HOOKS))
def test_a_deciding_hook_is_never_wired_as_an_mcp_tool(hook_name: str) -> None:
    """The regression itself. An mcp_tool entry for these is a silent no-op."""
    tool = f"hook_{hook_name}"
    wired_as_tool = [
        (event, matcher)
        for event, matcher, hook in _entries()
        if hook.get("type") == "mcp_tool" and hook.get("tool") == tool
    ]
    assert not wired_as_tool, (
        f"{tool} returns a verdict, and an mcp_tool hook cannot return one — "
        f"wired as mcp_tool at {wired_as_tool}. Wire it as a command tier "
        f"entry instead: {{'type': 'command', 'command': 'nx-hook', 'args': "
        f"['{hook_name.replace('_', '-')}']}}. See nexus.mcp.hooks.DECIDING_HOOKS."
    )


@pytest.mark.parametrize("hook_name", sorted(DECIDING_HOOKS))
def test_a_deciding_hook_has_a_command_tier_verb_to_be_wired_as(hook_name: str) -> None:
    """Refusing the tool tier is only half an answer; there must be a tier to take."""
    verb = hook_name.replace("_", "-")
    assert verb in VERB_TABLE, (
        f"{hook_name} may not be wired as an mcp_tool, but nx-hook has no "
        f"{verb!r} verb for it to be wired as instead. Add it to VERB_TABLE."
    )
    assert VERB_TABLE[verb] == f"nexus.hooks.{hook_name}", (
        f"nx-hook verb {verb!r} resolves to {VERB_TABLE[verb]}, not the "
        f"nexus.hooks.{hook_name} module the tool tier registers."
    )


@pytest.mark.parametrize("hook_name", sorted(DECIDING_HOOKS))
def test_a_deciding_hook_is_actually_wired_somewhere(hook_name: str) -> None:
    """A gate nobody wires is as inert as one wired on the wrong tier.

    This is the other half of the bug's shape. Moving the entry off
    ``mcp_tool`` satisfies the test above by DELETING it, which would
    leave the gate exactly as dead as it was and the suite exactly as
    green. So assert the command-tier entry exists and names the verb.
    """
    verb = hook_name.replace("_", "-")
    wired = [
        (event, matcher)
        for event, matcher, hook in _entries()
        if command_verb(hook) == verb
    ]
    assert wired, (
        f"no hooks.json entry runs `nx-hook {verb}`, directly or through the "
        f"nx-hook shim — {hook_name} is "
        f"registered and ported but fires on no event."
    )


#: The Claude Code release the tier rule was read and measured against. This module asserts a fact about a FILE in order to
#: enforce a fact about the HARNESS, and only the first half is checked here. If a later CLI lets `mcp_tool` carry a verdict,
#: or changes which events read one, these tests keep enforcing a rule that has stopped being true and nothing says so.
#: Re-read the hooks guide when this is far behind the CLI in use; `tests/hooks/test_deciding_verbs_end_to_end.py` is the
#: nearest thing to a behavioural check and it still only proves the command tier works, never that the tool tier does not.
_VERIFIED_AGAINST_CLI = "2.1.278"  # 2026-09-20

#: One payload per registered hook (``HOOK_TOOLS``): the input most likely to make it return a verdict, and whether a run on
#: it must print anything (a context-only hook that printed nothing would make the probe vacuous). A hook missing here fails
#: the test below, so a new hook cannot be registered without being classified by what it actually returns.
_PROBES: dict[str, tuple[dict, bool]] = {
    "auto_approve": ({"hook_event_name": "PreToolUse", "tool_name": "mcp__plugin_conexus_nexus__search", "tool_input": {}}, True),
    "subagent_start": (
        {"hook_event_name": "SubagentStart", "session_id": "probe", "agent_id": "probe-agent", "agent_type": "developer", "task": "t"}, True,
    ),
    "subagent_rules": ({"hook_event_name": "SubagentStart", "agent_type": "developer", "cwd": "."}, False),
}

_VERDICT_VALUES = frozenset({"allow", "deny", "ask", "block"})


def _verdict_of(stdout: str | None) -> str | None:
    """The verdict an envelope carries (a PreToolUse ``permissionDecision``, a top-level ``decision`` or a
    PermissionRequest ``behavior``), or ``None``."""
    if not stdout:
        return None
    envelope = json.loads(stdout)
    specific = envelope.get("hookSpecificOutput") or {}
    value = specific.get("permissionDecision") or envelope.get("decision") or (specific.get("decision") or {}).get("behavior")
    return value if value in _VERDICT_VALUES else None


def test_every_registered_hook_whose_verdict_matters_is_declared_deciding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """DECIDING_HOOKS is hand-kept; this is what keeps it honest, by running each registered hook on its probe payload.

    A hook that returns a verdict and is NOT listed is free to be wired as an ``mcp_tool``, where the verdict is discarded: the
    route this defect took to a release. Each registered hook is run on the payload that makes it decide (``_PROBES``) and the
    envelope it returns is read: it is in DECIDING_HOOKS exactly when it carries a verdict. The tool tier is non-empty, so the
    sweep over ``mcp_tool`` registrations below it examined something.
    """
    from nexus.hooks import subagent_work  # noqa: PLC0415 -- the dispatch's work row writes to an engine; none here

    monkeypatch.setattr(subagent_work, "register_start", lambda payload: False)
    monkeypatch.setenv("PATH", str(tmp_path))  # no nx: SubagentStart lists T1 through it when it can
    monkeypatch.setenv("HOME", str(tmp_path))
    missing = sorted(spec.name for spec in HOOK_TOOLS if spec.name not in _PROBES)
    assert not missing, f"registered hooks with no probe payload in _PROBES (classify them by what they return): {missing}"
    returned: dict[str, str | None] = {}
    for spec in HOOK_TOOLS:
        payload, must_speak = _PROBES[spec.name]
        result = spec.run(dict(payload))
        assert result.stdout or not must_speak, f"{spec.name} printed nothing on its probe payload; the probe examined nothing"
        returned[spec.name] = _verdict_of(result.stdout)
    assert any(returned.values()), "no registered hook returned a verdict on its probe; the probes are stale or no deciding hook is wired"
    declared = {name for name, verdict in returned.items() if verdict}
    assert declared == set(DECIDING_HOOKS), (
        f"hooks that return a verdict {sorted(declared)} differ from DECIDING_HOOKS {sorted(DECIDING_HOOKS)}: a verdict-returning hook "
        f"not listed there can be wired as an mcp_tool, where the verdict is discarded. (The tier rule was read and measured against "
        f"Claude Code CLI {_VERIFIED_AGAINST_CLI}; if that is far behind the CLI in use, re-read the hooks guide.)"
    )
    tool_tier = [h for _, _, h in _entries() if h.get("type") == "mcp_tool"]
    assert tool_tier, "no mcp_tool entries at all: either the tier was retired (say so here) or the walk is wrong"
    carrying = [h["tool"] for h in tool_tier if str(h.get("tool", "")).removeprefix("hook_") in declared]
    assert not carrying, f"hooks.json wires verdict-returning hooks as mcp_tool, where their verdict is discarded: {carrying}"


@pytest.mark.parametrize("hook_name", sorted(DECIDING_HOOKS))
def test_a_deciding_hooks_verdict_comes_back_from_its_registered_command(hook_name: str, tmp_path: Path) -> None:
    """Start the registered command entries for each deciding hook, as hooks.json declares them, and read the verdict off stdout.

    The harness reads a verdict only from a command-tier hook, so a hook that was moved to ``mcp_tool`` (or whose entry was
    deleted to satisfy a wiring check) has no registration left to run and fails here, whatever tier it sits on in the source.
    ``nx-hook`` on the box's PATH is this checkout's own dispatcher.
    """
    from tests.hooks._registered import Box  # noqa: PLC0415 -- the helper starts uv; collected only where this test runs

    verb = hook_name.replace("_", "-")
    payload, _ = _PROBES[hook_name]
    box = Box(tmp_path)
    box.fake("nx-hook", "from nexus._hook_runtime.entry import main\nmain()\n")
    wired = [
        (event, hook)
        for event, _matcher, hook in _entries()
        if command_verb(hook) == verb and event == payload["hook_event_name"]
    ]
    assert wired, f"no command-tier hooks.json entry runs `nx-hook {verb}` on {payload['hook_event_name']}: its verdict reaches nobody"
    for event, hook in wired:
        proc = box.run(hook, {"session_id": "deciding", **payload})
        assert proc.returncode == 0, (event, proc.returncode, proc.stderr)
        assert _verdict_of(proc.stdout) is not None, (event, proc.stdout, proc.stderr)


def _registered_hook_names() -> set[str]:
    return {spec.name for spec in HOOK_TOOLS}


def test_deciding_hooks_all_name_real_registered_hooks() -> None:
    """A typo in DECIDING_HOOKS silently protects nothing."""
    unknown = DECIDING_HOOKS - _registered_hook_names()
    assert not unknown, (
        f"DECIDING_HOOKS names hooks that are not registered in HOOK_TOOLS: {sorted(unknown)}"
    )
