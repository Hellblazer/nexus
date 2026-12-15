# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The ``codex-stop-review`` hook verb: a bounded continuation when a turn that edited files ends without its reviews (RDR-268 Step 7,
nexus-c6t9v.2.12).

Which Codex event can continue a turn (the bead's Step 0): ``Stop``. A Stop hook that prints ``{"decision":"block","reason":R}``
makes Codex run another model request with R as the next instruction (``codex-rs/hooks/src/engine/output_parser.rs`` at
rust-v0.177.4; observed against the 0.177.4 binary in tests/test_codex_hook_parser_live.py: status ``blocked``, a second request
holding R). ``continue:false`` stops the run instead. The Stop payload carries ``session_id`` (the thread), ``turn_id``,
``transcript_path`` (the rollout), ``stop_hook_active`` and ``last_assistant_message``.

THE RULE. The hook prints nothing (the stop is allowed) unless every one of these holds:

* ``NX_CODEX_REQUIRE_REVIEWS=1``: whether a review is required is a project's rule, so it is off by default;
* the payload names a thread, a turn and a readable rollout;
* the ending turn made an ``apply_patch`` call (:data:`EDIT_TOOLS`) and did not make a ``spawn_agent`` call whose ``task_name`` starts
  with each of :data:`REVIEW_ROLES`. Only the rollout's records of that turn count (each carries the turn id in
  ``internal_chat_message_metadata_passthrough``). A dispatch is what is checked: the hook cannot tell whether the reviewer found
  anything, or finished;
* this thread has used fewer than :data:`MAX_CONTINUATIONS_PER_TURN` continuations for this turn. The count is kept per thread id
  and turn id in ``<config dir>/codex-stop-review/<thread>.json``; a new turn id starts again at zero, a fork is a new thread.
  When Codex says it is already continuing (``stop_hook_active``) and the hook holds no count for the turn, the state was lost and
  the stop is allowed, so a lost file cannot make a loop.

The bound is 2: one continuation to dispatch, one to dispatch what the first missed or to repair a bad dispatch. Malformed or
missing input, an unreadable rollout and any error allow the stop. Codex fails a hook open by default and so does this one.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

from nexus._hook_runtime._io import HookResult

#: The most times this hook continues one turn of one thread.
MAX_CONTINUATIONS_PER_TURN: int = 2
#: Largest part of a rollout that is read, from its end: the ending turn is the last one.
TRANSCRIPT_MAX_BYTES: int = 16 * 1024 * 1024
REQUIRE_ENV: str = "NX_CODEX_REQUIRE_REVIEWS"
#: Tools that edit files, and the ``task_name`` prefixes of the two reviewers (``<role>_r<round>``, as the Codex guidance names them).
EDIT_TOOLS: tuple[str, ...] = ("apply_patch",)
REVIEW_ROLES: tuple[str, ...] = ("code_review_expert_", "substantive_critic_")
SPAWN_TOOL: str = "spawn_agent"
#: Code mode's tool; its script may call either tool above.
CODE_TOOL: str = "exec"
STATE_MAX_AGE_S: float = 2 * 24 * 3600

#: Code mode (the ``exec`` tool, the default of the current catalog models) records one ``custom_tool_call`` named ``exec`` whose
#: ``input`` is JavaScript; a tool the script calls appears as ``tools.<name>(...)`` inside it (observed against 0.177.4).
_CODE_EDIT = re.compile(r"\btools\.apply_patch\s*\(")
_CODE_SPAWN = re.compile(r"\btools\.spawn_agent\s*\(")
_TASK_NAME = re.compile(r"""\btask_name["']?\s*:\s*["']([A-Za-z0-9_]+)["']""")
_SPAWN_WINDOW = 2_000
_THREAD = re.compile(r"[0-9a-fA-F][0-9a-fA-F-]{7,63}")
_PASSTHROUGH = "internal_chat_message_metadata_passthrough"


def instruction(missing: list[str]) -> str:
    roles = " and ".join(f"`{role}r1`" for role in missing)
    return (
        "This turn changed files but has not dispatched its required review. Before you finish, call `spawn_agent` with `fork_turns` "
        f'set to "none" for each missing reviewer, with a `task_name` of {roles} (use `_r2` if that name is taken), a message that '
        "points the child at its role skill and carries the brief, and wait for its answer with `wait_agent`. Then fix or "
        "record every finding and report the result."
    )


def _tail(path: Path) -> list[str]:
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - TRANSCRIPT_MAX_BYTES)
        handle.seek(start)
        data = handle.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if start else lines


def turn_calls(path: Path, turn_id: str) -> tuple[bool, set[str]]:
    """Whether *turn_id* made an edit call, and the reviewer prefixes it dispatched."""
    edited, dispatched = False, set()
    for line in _tail(path):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        payload = record.get("payload") if isinstance(record, dict) else None
        if not isinstance(payload, dict) or record.get("type") != "response_item":
            continue
        meta = payload.get(_PASSTHROUGH)
        if not isinstance(meta, dict) or meta.get("turn_id") != turn_id:
            continue
        if payload.get("type") not in ("function_call", "custom_tool_call"):
            continue
        name = str(payload.get("name", "")).rsplit(".", 1)[-1]
        tasks: list[str] = []
        if name in EDIT_TOOLS:
            edited = True
        elif name == SPAWN_TOOL:
            try:
                tasks.append(json.loads(payload.get("arguments") or "{}").get("task_name", ""))
            except (ValueError, AttributeError):
                continue
        elif name == CODE_TOOL and isinstance(payload.get("input"), str):
            text = payload["input"]
            edited = edited or bool(_CODE_EDIT.search(text))
            for call in _CODE_SPAWN.finditer(text):
                found = _TASK_NAME.search(text[call.end():call.end() + _SPAWN_WINDOW])
                if found:
                    tasks.append(found[1])
        dispatched.update(role for role in REVIEW_ROLES for task in tasks if isinstance(task, str) and task.startswith(role))
    return edited, dispatched


def _state_path(thread: str) -> Path:
    from nexus.config import nexus_config_dir  # noqa: PLC0415 -- only a hook that may block reads the config directory

    return nexus_config_dir() / "codex-stop-review" / f"{thread}.json"


def _count(path: Path, turn_id: str) -> int | None:
    """The continuations this thread has used for *turn_id*, or None when the file holds no record for the turn."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(record, dict) and record.get("turn_id") == turn_id and isinstance(record.get("count"), int):
        return record["count"]
    return None


def _save(path: Path, turn_id: str, count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"turn_id": turn_id, "count": count}, handle)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    horizon = time.time() - STATE_MAX_AGE_S
    for other in [*path.parent.glob("*.json"), *path.parent.glob(".state.*.tmp")][:500]:  # the temp files a killed write left
        try:
            if other != path and other.stat().st_mtime < horizon:
                other.unlink()
        except OSError:
            continue


def decide(payload: object) -> str | None:
    """The continuation instruction for this Stop payload, or None to allow the stop."""
    if os.environ.get(REQUIRE_ENV) != "1" or not isinstance(payload, dict):
        return None
    thread, turn, transcript = payload.get("session_id"), payload.get("turn_id"), payload.get("transcript_path")
    if not (isinstance(thread, str) and _THREAD.fullmatch(thread) and isinstance(turn, str) and turn and isinstance(transcript, str)
            and transcript):
        return None
    edited, dispatched = turn_calls(Path(transcript), turn)
    missing = [role for role in REVIEW_ROLES if role not in dispatched]
    if not edited or not missing:
        return None
    state = _state_path(thread)
    used = _count(state, turn)
    if used is None:
        used = 0 if payload.get("stop_hook_active") is not True else MAX_CONTINUATIONS_PER_TURN
    if used >= MAX_CONTINUATIONS_PER_TURN:
        return None
    _save(state, turn, used + 1)
    return instruction(missing)


def run(payload: dict | None) -> HookResult:
    try:
        reason = decide(payload)
    except Exception:  # noqa: BLE001 -- a hook that cannot decide allows the stop, as Codex does for a hook that fails
        reason = None
    return HookResult(stdout=None if reason is None else json.dumps({"decision": "block", "reason": reason}))
