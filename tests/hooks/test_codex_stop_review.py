# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.12; src/nexus/hooks/codex_stop_review.py
# class: U
"""The bounded continuation hook for a missing required review (RDR-268 Step 7, second part).

Codex's Stop event continues a turn when a hook answers ``{"decision":"block","reason":...}``: the reason becomes the next
instruction (``codex-rs/hooks/src/engine/output_parser.rs``, verified against the binary in tests/test_codex_hook_parser_live.py).
The hook reads the thread's rollout (``transcript_path``) for the turn that is ending and blocks, with one fixed instruction,
when that turn edited files (an ``apply_patch`` call) and did not dispatch both reviewers (``spawn_agent`` with a ``task_name`` that
starts ``code_review_expert_`` and ``substantive_critic_``). It is off unless ``NX_CODEX_REQUIRE_REVIEWS=1``: whether a review is
required is the project's rule, and this repository's agents are not every user's. The count of continuations is kept per thread
and turn and stops at :data:`MAX_CONTINUATIONS_PER_TURN`; a new turn starts again at zero.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from nexus.hooks import codex_stop_review as stop
from tests._codex_hook_oracle import parser_verdict

THREAD = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d01"
FORK = "019b7c2e-4a10-7c11-8d3e-5f6a7b8c9d02"
TURN = "019b7c2e-5000-7c11-8d3e-000000000001"
NEXT_TURN = "019b7c2e-5000-7c11-8d3e-000000000002"


def _item(turn: str, kind: str, name: str, **fields: Any) -> dict:
    payload = {"type": kind, "name": name, "call_id": "c", "internal_chat_message_metadata_passthrough": {"turn_id": turn}, **fields}
    return {"type": "response_item", "payload": payload}


def _edit(turn: str = TURN) -> dict:
    return _item(turn, "custom_tool_call", "apply_patch", input="*** Begin Patch\n*** End Patch\n")


def _spawn(task: str, turn: str = TURN) -> dict:
    return _item(turn, "function_call", "spawn_agent", arguments=json.dumps({"task_name": task, "message": "m", "fork_turns": "none"}))


def _code(script: str, turn: str = TURN) -> dict:
    """Code mode: one ``exec`` call whose JavaScript calls the tools (the shape recorded by Codex 0.177.4 for a current model)."""
    return _item(turn, "custom_tool_call", "exec", input=script)


def _rollout(tmp_path: Path, *records: dict, name: str = "rollout.jsonl") -> Path:
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    monkeypatch.setenv("NX_CODEX_REQUIRE_REVIEWS", "1")


def _payload(path: Path | None, *, thread: str = THREAD, turn: str = TURN, active: bool = False) -> dict:
    return {"session_id": thread, "turn_id": turn, "transcript_path": str(path) if path else None, "hook_event_name": "Stop",
            "stop_hook_active": active, "last_assistant_message": "done", "cwd": str(Path.cwd()), "model": "m"}


def _blocks(result: Any) -> bool:
    return result.stdout is not None and json.loads(result.stdout).get("decision") == "block"


def test_an_edit_turn_without_either_review_continues_once_with_the_fixed_instruction(tmp_path: Path) -> None:
    result = stop.run(_payload(_rollout(tmp_path, _edit())))
    body = json.loads(result.stdout)
    assert body == {"decision": "block", "reason": body["reason"]}
    assert "code_review_expert_" in body["reason"] and "substantive_critic_" in body["reason"] and "spawn_agent" in body["reason"]
    assert parser_verdict("Stop", result.stdout) is None, "the response is one Codex accepts"


def test_a_turn_with_one_review_names_only_the_missing_one(tmp_path: Path) -> None:
    path = _rollout(tmp_path, _edit(), _spawn("code_review_expert_r1"))
    reason = json.loads(stop.run(_payload(path)).stdout)["reason"]
    assert "substantive_critic_" in reason and "code_review_expert_" not in reason


def test_a_turn_with_both_reviews_does_not_continue(tmp_path: Path) -> None:
    path = _rollout(tmp_path, _edit(), _spawn("code_review_expert_r1"), _spawn("substantive_critic_r1"))
    assert stop.run(_payload(path)).stdout is None


def test_a_turn_without_an_edit_does_not_continue(tmp_path: Path) -> None:
    assert stop.run(_payload(_rollout(tmp_path, _item(TURN, "function_call", "exec_command", arguments="{}")))).stdout is None


def test_only_the_ending_turns_calls_count(tmp_path: Path) -> None:
    earlier = _rollout(tmp_path, _spawn("code_review_expert_r1", NEXT_TURN), _spawn("substantive_critic_r1", NEXT_TURN), _edit(TURN))
    assert _blocks(stop.run(_payload(earlier))), "the reviews belong to another turn"
    other_edit = _rollout(tmp_path, _edit(NEXT_TURN), name="other.jsonl")
    assert stop.run(_payload(other_edit)).stdout is None, "the edit belongs to another turn"


def test_it_is_off_unless_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _rollout(tmp_path, _edit())
    for value in (None, "", "0", "false"):
        if value is None:
            monkeypatch.delenv("NX_CODEX_REQUIRE_REVIEWS")
        else:
            monkeypatch.setenv("NX_CODEX_REQUIRE_REVIEWS", value)
        assert stop.run(_payload(path)).stdout is None, value


def test_the_bound_stops_a_loop_and_a_new_turn_resets_it(tmp_path: Path) -> None:
    assert stop.MAX_CONTINUATIONS_PER_TURN == 2
    path = _rollout(tmp_path, _edit(), _edit(NEXT_TURN))
    first = stop.run(_payload(path))
    second = stop.run(_payload(path, active=True))
    third = stop.run(_payload(path, active=True))
    assert [_blocks(r) for r in (first, second, third)] == [True, True, False]
    assert _blocks(stop.run(_payload(path, turn=NEXT_TURN))), "a new turn starts again at zero"
    assert _blocks(stop.run(_payload(path, turn=NEXT_TURN, active=True)))
    assert not _blocks(stop.run(_payload(path, turn=NEXT_TURN, active=True)))


def test_the_count_is_per_thread_so_a_fork_has_its_own(tmp_path: Path) -> None:
    path = _rollout(tmp_path, _edit())
    for _ in range(stop.MAX_CONTINUATIONS_PER_TURN):
        assert _blocks(stop.run(_payload(path)))
    assert not _blocks(stop.run(_payload(path)))
    assert _blocks(stop.run(_payload(path, thread=FORK))), "the fork is a new thread and a new count"


def test_a_continuation_flag_with_no_record_of_ours_allows_the_stop(tmp_path: Path) -> None:
    """Codex says it is already continuing and this hook has no count for the turn: the state was lost, so do not risk a loop."""
    assert stop.run(_payload(_rollout(tmp_path, _edit()), active=True)).stdout is None


@pytest.mark.parametrize("breakage", ["no-path", "missing-file", "garbage", "no-turn", "no-thread", "not-a-dict-payload", "empty-file"])
def test_malformed_input_allows_the_stop(tmp_path: Path, breakage: str) -> None:
    good = _payload(_rollout(tmp_path, _edit()))
    payload: Any = {
        "no-path": _payload(None), "missing-file": _payload(tmp_path / "gone.jsonl"), "no-turn": {**good, "turn_id": None},
        "no-thread": {**good, "session_id": "../x"}, "not-a-dict-payload": None, "garbage": good, "empty-file": good,
    }[breakage]
    if breakage == "garbage":
        Path(good["transcript_path"]).write_text("not json\n{\"type\": 3}\n[1]\n", encoding="utf-8")
    if breakage == "empty-file":
        Path(good["transcript_path"]).write_text("", encoding="utf-8")
    assert stop.run(payload).stdout is None


def test_a_rollout_larger_than_the_cap_is_read_from_its_tail(tmp_path: Path) -> None:
    filler = {"type": "event_msg", "payload": {"type": "token_count", "pad": "x" * 2000}}
    records = [filler] * ((stop.TRANSCRIPT_MAX_BYTES // 2000) + 50) + [_edit()]
    path = _rollout(tmp_path, *records)
    assert path.stat().st_size > stop.TRANSCRIPT_MAX_BYTES
    assert _blocks(stop.run(_payload(path)))


def test_the_instruction_is_the_same_every_time_and_bounded(tmp_path: Path) -> None:
    path = _rollout(tmp_path, _edit())
    first = json.loads(stop.run(_payload(path)).stdout)["reason"]
    second = json.loads(stop.run(_payload(path, active=True)).stdout)["reason"]
    assert first == second and len(first.encode()) <= 1_000


def test_old_state_files_are_pruned(tmp_path: Path) -> None:
    directory = tmp_path / "nx" / "codex-stop-review"
    directory.mkdir(parents=True)
    old = directory / "019b0000-0000-7000-8000-000000000001.json"
    old.write_text("{}", encoding="utf-8")
    os.utime(old, (0, 0))
    leftover = directory / ".state.q1w2e3.tmp"  # a write killed between create and rename
    leftover.write_text("{", encoding="utf-8")
    os.utime(leftover, (0, 0))
    stop.run(_payload(_rollout(tmp_path, _edit())))
    assert not old.exists() and not leftover.exists()


def test_through_nx_hook_with_the_codex_flag_the_continuation_is_what_codex_accepts(tmp_path: Path) -> None:
    path = _rollout(tmp_path, _edit())
    env = {**os.environ, "NEXUS_CONFIG_DIR": str(tmp_path / "nx2"), "HOME": str(tmp_path / "home"), "NX_CODEX_REQUIRE_REVIEWS": "1"}
    done = subprocess.run([sys.executable, "-m", "nexus._hook_runtime.entry", "codex-stop-review", "--codex"],
                          input=json.dumps(_payload(path)), capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert parser_verdict("Stop", done.stdout) is None and json.loads(done.stdout)["decision"] == "block"


def test_code_mode_edits_and_dispatches_are_read_from_the_exec_script(tmp_path: Path) -> None:
    edit = _code('text(await tools.apply_patch("*** Begin Patch\\n*** Add File: a.txt\\n+hello\\n*** End Patch"))\n')
    assert _blocks(stop.run(_payload(_rollout(tmp_path, edit)))), "an apply_patch inside an exec script is an edit"
    one = _code('await tools.spawn_agent({task_name: "code_review_expert_r1", message: "m", fork_turns: "none"})')
    both = _code('await tools.spawn_agent({"task_name": "substantive_critic_r1", "message": "m"});')
    reason = json.loads(stop.run(_payload(_rollout(tmp_path, edit, one, name="b.jsonl"), thread=FORK)).stdout)["reason"]
    assert "substantive_critic_" in reason and "code_review_expert_" not in reason
    assert stop.run(_payload(_rollout(tmp_path, edit, one, both, name="c.jsonl"), thread=FORK, turn=TURN)).stdout is None


def test_an_exec_script_that_only_reads_is_not_an_edit(tmp_path: Path) -> None:
    assert stop.run(_payload(_rollout(tmp_path, _code('text(await tools.exec_command({cmd: "ls"}))')))).stdout is None
