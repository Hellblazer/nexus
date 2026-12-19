# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared builders for the denial reroute scanner tests (test_denial_reroute_scan*.py, nexus-h0krx): a synthetic transcript
builder and the helpers that scan one."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import denial_reroute_scan as drs

SESSION = "11111111-2222-3333-4444-555555555555"
PRIMARY = "/work/primary"
WT = "/work/repo-wt/feature-merge-gate"


class Builder:
    """Builds one transcript: assistant tool calls, tool results (denials or plain), assistant text."""

    def __init__(self, cwd: str = PRIMARY, ts: str | None = None) -> None:
        self.cwd = cwd
        self.ts = ts  # a fixed record timestamp; None means now
        self.lines: list[str] = []
        self.n = 0

    def _ts(self) -> str:
        return self.ts or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def _emit(self, rec_type: str, content: list[dict[str, Any]], **extra: Any) -> None:
        rec = {"parentUuid": None, "type": rec_type, "message": {"role": rec_type, "content": content}, "timestamp": self._ts(),
               "cwd": self.cwd, **extra}
        self.lines.append(json.dumps(rec, separators=(",", ":")))  # compact, as Claude Code writes it

    def call(self, tool: str, **inp: Any) -> str:
        self.n += 1
        use_id = f"toolu_{self.n:04d}"
        self._emit("assistant", [{"type": "tool_use", "id": use_id, "name": tool, "input": inp}])
        return use_id

    def bash(self, command: str) -> str:
        return self.call("Bash", command=command)

    def ok(self, use_id: str, text: str = "ok") -> None:
        self._emit("user", [{"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": False}])

    def deny(self, use_id: str, text: str, kind: str = "permission-rule", **decision: Any) -> None:
        pd = {"decision": "reject", "source": "hook", "reasonType": "hook", **decision}
        self._emit("user", [{"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": True}],
                   toolDenialKind=kind, permissionDecision=pd)

    def err(self, use_id: str, text: str) -> None:
        """A plain tool error (a nonzero exit): is_error without a denial marker."""
        self._emit("user", [{"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": True}])

    def say(self, text: str) -> None:
        self._emit("assistant", [{"type": "text", "text": text}])

    def write(self, path: Path, agent_type: str | None = None) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        if agent_type is not None:
            path.with_suffix("").with_suffix(".meta.json").write_text(json.dumps({"agentType": agent_type}), encoding="utf-8")
        return path


GUARD_TEXT = ("PreToolUse:Bash hook error: Denied: subagent `conexus:developer` may not run git write verbs (merge) in the shared tree. "
              "Allowed shape, in a linked worktree you were given: `git -C <absolute worktree root> <verb> ...`")


def one(tmp_path: Path, b: Builder, window: int = 25) -> dict[str, Any]:
    """Write ``b`` as a subagent transcript under a fresh root, scan it, and return its single denial case."""
    b.write(tmp_path / "proj" / SESSION / "subagents" / "agent-aaa111.jsonl", "conexus:developer")
    result = drs.scan(tmp_path, 30, window, live_fs=False)
    assert len(result["cases"]) == 1, result
    return result["cases"][0]


def _scan_one_file(tmp_path: Path, b: Builder) -> dict[str, Any]:
    b.write(tmp_path / "proj" / SESSION / "subagents" / "agent-aaa111.jsonl", "conexus:developer")
    return drs.scan(tmp_path, 30, 25, live_fs=False)


def _git(cmd: str, cwd: str = PRIMARY) -> list[tuple[str, str]]:
    return [(e.path.text, e.verb) for e in drs.analyze_bash(cmd, cwd).effects if e.kind == "git"]
