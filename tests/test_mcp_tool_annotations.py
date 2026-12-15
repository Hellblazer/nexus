# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24; src/nexus/mcp
# class: U
"""Which Nexus MCP tools Codex asks approval for (RDR-268).

Codex prompts for an MCP tool call unless the tool says it is read-only, or says both that it is not destructive and
that it does not reach an open world; a hint left out counts as true (``mcp_tool_call.rs`` at rust-v0.177.4). In
``codex exec`` a call that needs approval is cancelled, so a local write with only ``destructiveHint: false`` fails
there. Each tool's annotations are held to that rule, and the tools that may still prompt are named.
"""
from __future__ import annotations

import pytest
from mcp.types import ToolAnnotations

from nexus.mcp import catalog, codex_profile, core

#: Tools Codex should still ask about: a delete, a merge that deletes, an install, an outbound request. ``tuple_ack`` is
#: not one: acknowledging a claimed mail is the normal consume step of reading mail, so a prompt on each ack would stop
#: the mailbox loop, and ``codex exec`` cancels the call.
STILL_PROMPT: dict[str, set[str]] = {
    "nexus": {
        "memory_delete", "memory_consolidate", "answer_plan_delete", "plan_delete",
        "setup", "daemon_uninstall",
        "hook_auto_approve", "hook_subagent_rules", "hook_subagent_start",
    },
    "nexus-catalog": {"register"},
}


def _needs_approval(annotations) -> bool:
    """Codex's rule: a tool runs without a prompt when read-only, or when destructive and open-world are both false."""
    if annotations is None:
        return True
    if annotations.read_only_hint is True:
        return False
    return annotations.destructive_hint is not False or annotations.open_world_hint is not False


@pytest.fixture(scope="module")
def tools() -> dict[str, dict[str, object]]:
    """Each tool with the annotations a Codex host is shown (the profile adds two; a Claude host keeps what is declared)."""
    out: dict[str, dict[str, object]] = {}
    for server in (core.mcp, catalog.mcp):
        out[server.name] = {}
        for t in server._tool_manager.list_tools():
            out[server.name][t.name] = t.model_copy(update={"annotations": codex_profile.codex_annotations(t.name, t.annotations)})
    return out


def test_the_tools_that_prompt_are_exactly_the_named_ones(tools) -> None:
    assert sum(len(t) for t in tools.values()) >= 60, "the sweep must see both servers' tools"
    prompting = {server: {name for name, tool in by_name.items() if _needs_approval(tool.annotations)}
                 for server, by_name in tools.items()}
    assert prompting == STILL_PROMPT


@pytest.mark.parametrize("server, name", [
    ("nexus", "scratch"), ("nexus", "scratch_manage"), ("nexus", "memory_put"), ("nexus", "store_put"),
    ("nexus", "mailbox_send"), ("nexus", "tuple_out"), ("nexus", "tuple_in"), ("nexus", "tuple_ack"), ("nexus", "tuple_nack"),
    ("nexus", "tuple_renew"), ("nexus", "tuple_release"), ("nexus", "tuple_subscribe"),
    ("nexus", "tuple_unsubscribe"), ("nexus", "nx_answer"), ("nexus", "answer_plan_save"),
    ("nexus-catalog", "update"), ("nexus-catalog", "link"),
])
def test_a_local_non_destructive_write_states_both_hints(tools, server, name) -> None:
    annotations = tools[server][name].annotations
    assert annotations is not None and annotations.read_only_hint is False
    assert annotations.destructive_hint is False and annotations.open_world_hint is False


@pytest.mark.parametrize("server, name", [
    ("nexus", "memory_delete"), ("nexus", "memory_consolidate"), ("nexus", "answer_plan_delete"),
    ("nexus", "daemon_uninstall"),
])
def test_a_deleting_tool_stays_destructive(tools, server, name) -> None:
    assert tools[server][name].annotations.destructive_hint is True


def test_setup_status_is_read_only_and_setup_reaches_the_network(tools) -> None:
    assert tools["nexus"]["setup_status"].annotations.read_only_hint is True
    assert tools["nexus"]["setup"].annotations.open_world_hint is True
    assert tools["nexus-catalog"]["register"].annotations.open_world_hint is True


def test_a_claude_host_keeps_the_setup_tools_without_annotations() -> None:
    """RDR-228: the stand-in and the real server give no hints, so an application that remembered one sees the same."""
    declared = {t.name: t for t in core.mcp._tool_manager.list_tools()}
    assert declared["setup"].annotations is None and declared["setup_status"].annotations is None


def test_the_rule_flags_a_tool_that_leaves_the_open_world_hint_out() -> None:
    # Non-vacuity: the pre-change annotation of every local write.
    assert _needs_approval(ToolAnnotations(read_only_hint=False, destructive_hint=False)) is True
    assert _needs_approval(ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)) is False
    assert _needs_approval(ToolAnnotations(read_only_hint=True)) is False
