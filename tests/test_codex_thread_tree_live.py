# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-o5x5r; src/nexus/mcp/ci_push_claim.py, src/nexus/mcp/thread_identity.py
"""What a real Codex sends an MCP server to tell a delegated child from the thread the user talks to (nexus-o5x5r).

``ci_push_claim`` refuses a child's call: the push lines are the parent's to claim. Its test is ``_meta.sessionId`` (the root
thread's id) against ``_meta.threadId``. This drives a real Codex (``tests/_codex_guard_lab.py``, a scripted model, no credential) whose
profile has a recorder MCP server (``tests/_codex_meta_recorder_mcp.py``) that writes both ids of every ``tools/call``, and has the
parent, a spawned child, that child's own child and a forked child each call it. Without a Codex binary these skip.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests._codex_guard_lab import GuardLab, clean_tree, codex_binary, lab_dir, make_repos

CODEX = codex_binary()
pytestmark = [pytest.mark.skipif(CODEX is None, reason="no Codex CLI (set NX_CODEX_BIN)"),
              pytest.mark.skipif(sys.platform == "win32", reason="the lab quotes its commands for a POSIX shell")]
RECORDER = Path(__file__).with_name("_codex_meta_recorder_mcp.py")


def _call(label: str) -> tuple[Any, ...]:
    return ("tool", label, "mcp__recorder", "record", {"label": label})


def _drive(v2: bool, fork_args: dict[str, Any], scripts: dict[str, list[tuple[Any, ...]]]) -> dict[str, dict[str, str]]:
    assert CODEX is not None
    root, repo_root = lab_dir("tree-lab-"), lab_dir("tree-repo-")
    log = root / "recorder.log"
    try:
        lab = GuardLab(CODEX, root, v2=v2)
        try:
            lab.add_mcp_server("recorder", sys.executable, [str(RECORDER)], {"RECORDER_LOG": str(log)})
            lab.trust(root)
            run = lab.scenario(make_repos(repo_root), "workspace-write", scripts)
        finally:
            lab.close()
        assert run.status == "completed", run.status
        seen = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return {row["label"]: row for row in seen}
    finally:
        clean_tree(root)
        clean_tree(repo_root)


def test_a_spawned_child_a_childs_child_and_a_forked_child_each_carry_the_roots_session_id_and_their_own_thread_id() -> None:
    calls = _drive(False, {"fork_context": True}, {
        "PARENT": [_call("parent"), ("spawn", "CHILD", "default"), ("wait", "CHILD"), ("spawn", "FORKED", None, {"fork_context": True}),
                   ("wait", "FORKED")],
        "CHILD": [_call("child"), ("spawn", "GRAND", "default"), ("wait", "GRAND")],
        "GRAND": [_call("grandchild")],
        "FORKED": [_call("forked")]})
    assert set(calls) == {"parent", "child", "grandchild", "forked"}, calls
    root = calls["parent"]["threadId"]
    assert calls["parent"]["sessionId"] == root, "the thread the user talks to: its session id is its own thread id"
    for label in ("child", "grandchild", "forked"):
        assert calls[label]["sessionId"] == root, f"{label}: the session id is the root thread's"
        assert calls[label]["threadId"] != root, f"{label}: the thread id is its own"
    assert len({calls[label]["threadId"] for label in calls}) == 4


def test_the_collaboration_tools_children_are_told_apart_the_same_way() -> None:
    calls = _drive(True, {"fork_turns": "all"}, {
        "PARENT": [_call("parent"), ("spawn", "CHILD", "default"), ("wait", "CHILD"), ("spawn", "FORKED", None, {"fork_turns": "all"}),
                   ("wait", "FORKED")],
        "CHILD": [_call("child")],
        "FORKED": [_call("forked")]})
    assert set(calls) == {"parent", "child", "forked"}, calls
    root = calls["parent"]["threadId"]
    assert calls["parent"]["sessionId"] == root
    assert all(calls[k]["sessionId"] == root and calls[k]["threadId"] != root for k in ("child", "forked"))
