# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.3.5; scripts/codex/phase3_ctx.py; scripts/codex/phase3_engine.py
# class: U
"""Who took a message the hook's peek showed (RDR-268 Step 14, nexus-c6t9v.3.5).

A mailbox peek reads and takes nothing. After the prompt a message may still be gone from the pending list because the MODEL, told by
the mailbox skill, claimed and acked it with ``tuple_in`` and ``tuple_ack``; that is the model's act, after the hook. What the part must
catch is a claim or ack the hook (or the server it runs) made. The engine records every request that touched a message and the
harness reads the model's own tool calls from Codex's ``item/completed`` events; a touch no tool call of the thread explains is the
hook's.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

if os.name == "nt":  # the harness drives POSIX Codex homes
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "codex"))
import phase3_ctx as ctxm  # noqa: E402
import phase3_engine as engine_mod  # noqa: E402

LIFE = 3600.0
THREAD = "019b0000-aaaa-7bbb-8ccc-0000000000cc"
BOX = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}, "claimant": "i101", "lease_s": 30}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def step(self, seconds: float = 1.0) -> float:
        self.now += seconds
        return self.now


def _setup() -> tuple[engine_mod.StubIdentityEngine, Clock, dict[str, Any], str]:
    clock = Clock()
    engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
    owner = engine.handle("POST", "/v1/identity", None, {})[1]
    return engine, clock, owner, engine.deliver("i101", "i900", "to the codex thread")


def _peek(engine: engine_mod.StubIdentityEngine, owner: dict[str, Any]) -> list[str]:
    return [m["id"] for m in engine.handle("POST", "/v1/tuples/mailbox_peek", owner["identity_token"], {})[1]["messages"]]


def _claim_and_ack(engine: engine_mod.StubIdentityEngine, clock: Clock, owner: dict[str, Any]) -> str:
    token = owner["identity_token"]
    claim = engine.handle("POST", "/v1/tuples/in", token, BOX)[1]
    clock.step()
    engine.handle("POST", "/v1/tuples/ack", token, {"claim_id": claim["claim_id"], "claimant": "i101"})
    return claim["claim_id"]


def _item(tool: str, *, thread: str = THREAD, kind: str = "mcpToolCall") -> dict[str, Any]:
    item = {"id": "call_1", "type": kind, "server": "nexus", "tool": tool, "status": "completed", "arguments": {}}
    return {"method": "item/completed", "params": {"threadId": thread, "turnId": "t1", "item": item}, "_at": 1.0}


class TestEngineRecordsWhatTouchedAMessage:
    def test_a_claim_and_an_ack_are_touches_and_a_read_is_not(self) -> None:
        engine, clock, owner, msg = _setup()
        assert _peek(engine, owner) == [msg]
        engine.handle("POST", "/v1/tuples/rd", None, {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}})
        engine.handle("POST", "/v1/tuples/rdp", None, {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}})
        assert engine.mail[0].touches == []
        _claim_and_ack(engine, clock, owner)
        assert [(t.route, t.claimant) for t in engine.mail[0].touches] == [("/v1/tuples/in", "i101"), ("/v1/tuples/ack", "i101")]
        assert [t.at_s for t in engine.mail[0].touches] == [100.0, 101.0]

    def test_a_refused_request_touches_nothing(self) -> None:
        engine, _, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", None, BOX)  # no token: 403
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], {**BOX, "keys_pattern": {}})  # 400
        engine.handle("POST", "/v1/tuples/ack", owner["identity_token"], {"claim_id": "never", "claimant": "i101"})  # 404
        assert engine.mail[0].touches == [] and engine.mail[0].state == "pending"

    def test_touches_since_lists_every_message_oldest_first_with_the_mail_id(self) -> None:
        engine, clock, owner, first = _setup()
        _claim_and_ack(engine, clock, owner)
        clock.step()
        second = engine.deliver("i101", "i900", "later")
        clock.step()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)
        got = engine.touches_since(0.0)
        assert [(m, t.route) for m, t in got] == [(first, "/v1/tuples/in"), (first, "/v1/tuples/ack"), (second, "/v1/tuples/in")]
        assert [m for m, _ in engine.touches_since(102.0)] == [second]


class TestModelToolCalls:
    def test_only_the_mcp_tool_calls_of_this_thread_are_read(self) -> None:
        events = [_item("tuple_in"), _item("tuple_ack"), _item("shell", kind="commandExecution"), _item("tuple_in", thread="other"),
                  {"method": "hook/completed", "params": {"threadId": THREAD, "run": {}}, "_at": 2.0},
                  {"method": "item/completed", "params": {"threadId": THREAD, "item": {"type": "contextCompaction"}}, "_at": 3.0}]
        assert ctxm.model_tool_calls(events, THREAD) == ["tuple_in", "tuple_ack"]

    def test_an_event_that_does_not_look_like_a_tool_call_is_skipped_not_guessed(self) -> None:
        events = [{"method": "item/completed", "params": {"threadId": THREAD, "item": {"type": "mcpToolCall"}}, "_at": 1.0},
                  {"method": "item/completed", "params": {"threadId": THREAD}, "_at": 1.0}]
        assert ctxm.model_tool_calls(events, THREAD) == []


class TestWhoHandled:
    def test_no_request_took_the_message_is_ok_and_says_so(self) -> None:
        engine, _, owner, _ = _setup()
        _peek(engine, owner)
        handled = ctxm.who_handled(engine, [])
        assert handled.ok and handled.touched == [] and "no claim, ack or hand-back reached the engine" in handled.describe(0.0)

    def test_a_claim_and_ack_that_the_models_own_tool_calls_explain_are_the_models(self) -> None:
        engine, clock, owner, msg = _setup()
        assert _peek(engine, owner) == [msg]  # the hook's read showed it first
        clock.step()
        _claim_and_ack(engine, clock, owner)
        handled = ctxm.who_handled(engine, ["tuple_in", "tuple_ack"])
        assert handled.ok and [tool for _, _, tool in handled.by_model] == ["tuple_in", "tuple_ack"]
        text = handled.describe(100.0)
        assert "tuple_in" in text and "tuple_ack" in text and "+1.0 s" in text and "the model" in text
        assert engine.mail[0].consumed  # gone from the pending list, and that is no failure

    def test_a_claim_with_no_tool_call_behind_it_is_the_hooks_and_fails(self) -> None:
        engine, _, owner, msg = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # what a hook that claimed would send
        handled = ctxm.who_handled(engine, [])
        assert not handled.ok and [m for m, _ in handled.unexplained] == [msg]
        text = handled.describe(100.0)
        assert "POST /v1/tuples/in" in text and "no model tool call explains" in text and msg[:12] in text

    @pytest.mark.parametrize("calls", [["tuple_ack"], ["tuple_rd", "mailbox_peek"], ["tuple_nack"], []])
    def test_a_claim_is_explained_only_by_a_tuple_in_call(self, calls: list[str]) -> None:
        engine, _, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)
        assert not ctxm.who_handled(engine, calls).ok

    def test_one_tool_call_explains_one_request_and_a_second_claim_is_the_hooks(self) -> None:
        engine, clock, owner, _ = _setup()
        engine.deliver("i101", "i900", "second")
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)
        clock.step()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], {**BOX, "claimant": "i101-b"})
        handled = ctxm.who_handled(engine, ["tuple_in"])
        assert not handled.ok and len(handled.by_model) == 1 and len(handled.unexplained) == 1

    def test_the_probe_claim_inp_has_no_tool_so_it_is_never_the_models(self) -> None:
        engine, _, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/inp", owner["identity_token"], BOX)
        assert not ctxm.who_handled(engine, ["tuple_in", "tuple_inp"]).ok

    def test_a_hand_back_and_a_renew_are_explained_by_their_own_tools(self) -> None:
        engine, clock, owner, _ = _setup()
        token = owner["identity_token"]
        claim = engine.handle("POST", "/v1/tuples/in", token, BOX)[1]
        body = {"claim_id": claim["claim_id"], "claimant": "i101"}
        for op, extra in (("renew", {"lease_s": 30}), ("release", {})):
            clock.step()
            engine.handle("POST", f"/v1/tuples/{op}", token, {**body, **extra})
        assert ctxm.who_handled(engine, ["tuple_in", "tuple_renew", "tuple_release"]).ok
        assert not ctxm.who_handled(engine, ["tuple_in", "tuple_renew"]).ok

    def test_since_leaves_out_what_came_before_it(self) -> None:
        engine, clock, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # an earlier prompt's
        clock.step(10)
        assert ctxm.who_handled(engine, [], since_s=clock.now).ok and not ctxm.who_handled(engine, []).ok
