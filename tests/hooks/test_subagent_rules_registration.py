# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rules hook's tool is declared in every place a hook tool is (RDR-261 Phase 1 Step 4, nexus-y1ijm.2).

A second ``SubagentStart`` registration in ``conexus/hooks/hooks.json`` calls ``hook_subagent_rules`` on the conexus server; the
tool is a ``HookToolSpec`` in ``HOOK_TOOLS`` (which registers it) and is named in ``_ALLOWED_HOOK_TOOLS`` (which lists hook tools by
name). The tool's bound sits under the registration's timeout, as ``hook_subagent_start``'s does.
"""
from __future__ import annotations

import json
from pathlib import Path

from nexus.hooks import subagent_rules
from nexus.hooks.auto_approve import _ALLOWED_HOOK_TOOLS
from nexus.mcp.hooks import HOOK_TOOLS

HOOKS_JSON = Path(__file__).resolve().parents[2] / "conexus" / "hooks" / "hooks.json"
SERVER = "plugin:conexus:nexus"


def _subagent_start_hooks() -> list[dict]:
    spec = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    return [h for group in spec["hooks"]["SubagentStart"] for h in group["hooks"]]


def test_the_tool_is_a_hook_tool_spec_bound_under_the_registrations_timeout() -> None:
    (spec,) = [s for s in HOOK_TOOLS if s.name == "subagent_rules"]
    # by name, not identity: a test that reloads the module (broken_audience_import) rebinds ``run`` after HOOK_TOOLS took it
    assert (spec.run.__module__, spec.run.__name__) == ("nexus.hooks.subagent_rules", "run") == (subagent_rules.__name__, "run")
    assert spec.fields == ("agent_type", "cwd")
    assert set(spec.field_docs) == {"agent_type", "cwd"}
    (hook,) = [h for h in _subagent_start_hooks() if h.get("tool") == "hook_subagent_rules"]
    assert spec.timeout_s < hook["timeout"]


def test_the_tool_is_auto_approved_by_name() -> None:
    assert "mcp__plugin_conexus_nexus__hook_subagent_rules" in _ALLOWED_HOOK_TOOLS


def test_hooks_json_has_two_subagent_start_string_sources_each_with_its_own_tool() -> None:
    hooks = _subagent_start_hooks()
    assert [(h["type"], h["server"], h["tool"]) for h in hooks] == [
        ("mcp_tool", SERVER, "hook_subagent_start"), ("mcp_tool", SERVER, "hook_subagent_rules"),
    ]
    rules = hooks[1]
    assert rules["input"] == {"agent_type": "${agent_type}", "cwd": "${cwd}"}, "only the two fields the rules hook reads"
    assert rules["timeout"] == 10
