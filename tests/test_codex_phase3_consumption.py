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

import itertools

import json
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
from phase3_requests import ModelCall  # noqa: E402


_MINTS = itertools.count(1)


def _mint_body() -> dict[str, Any]:
    """Process evidence for one mint: a fresh session on a fresh pid, as the product's own mint carries (missing_evidence otherwise)."""
    n = next(_MINTS)
    return {"session_id": f"s-mint-{n}", "host": "host-a", "pid": 1000 + n, "started_at": 1000 + n,
            "proc_start": "2026-12-18T10:00:00Z"}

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
    owner = engine.handle("POST", "/v1/identity", None, _mint_body())[1]
    return engine, clock, owner, engine.deliver("i101", "i900", "to the codex thread")


def _peek(engine: engine_mod.StubIdentityEngine, owner: dict[str, Any]) -> list[str]:
    return [m["id"] for m in engine.handle("POST", "/v1/tuples/mailbox_peek", owner["identity_token"], {})[1]["messages"]]


def _claim_and_ack(engine: engine_mod.StubIdentityEngine, clock: Clock, owner: dict[str, Any]) -> str:
    token = owner["identity_token"]
    claim = engine.handle("POST", "/v1/tuples/in", token, BOX)[1]
    clock.step()
    engine.handle("POST", "/v1/tuples/ack", token, {"claim_id": claim["claim_id"], "claimant": "i101"})
    return claim["claim_id"]


def _item(tool: str, *, thread: str = THREAD, kind: str = "mcpToolCall", server: str = "nexus", status: str = "completed",
          ident: str = "call_1", at: float = 1.0, **extra: Any) -> dict[str, Any]:
    item = {"id": ident, "type": kind, "server": server, "tool": tool, "status": status, "arguments": {}, **extra}
    return {"method": "item/completed", "params": {"threadId": thread, "turnId": "t1", "item": item}, "_at": at}


def _started(ident: str, at: float, thread: str = THREAD) -> dict[str, Any]:
    item = {"id": ident, "type": "mcpToolCall", "server": "nexus", "tool": "x", "status": "inProgress"}
    return {"method": "item/started", "params": {"threadId": thread, "item": item}, "_at": at}


def _call(tool: str, start: float, end: float, **arguments: Any) -> ModelCall:
    return ModelCall(tool, start, end, f"{tool}@{start}", arguments=arguments)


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
    def test_only_the_completed_nexus_mcp_tool_calls_of_this_thread_are_read(self) -> None:
        events = [_item("tuple_in", ident="a"), _item("tuple_ack", ident="b"), _item("shell", kind="commandExecution"),
                  _item("tuple_in", thread="other"), _item("tuple_in", server="other", ident="c"),
                  _item("tuple_in", status="declined", ident="e"),
                  _item("tuple_in", status="inProgress", ident="f"),
                  {"method": "hook/completed", "params": {"threadId": THREAD, "run": {}}, "_at": 2.0},
                  {"method": "item/completed", "params": {"threadId": THREAD, "item": {"type": "contextCompaction"}}, "_at": 3.0}]
        assert [(c.tool, c.id) for c in ctxm.model_tool_calls(events, THREAD)] == [("tuple_in", "a"), ("tuple_ack", "b")]

    def test_a_call_codex_marked_failed_is_kept_flagged_and_declined_and_running_calls_are_not(self) -> None:
        events = [_item("tuple_rd", ident="a"), _item("tuple_rd", status="failed", ident="b"), _item("tuple_rd", status="declined", ident="c"),
                  _item("tuple_rd", status="inProgress", ident="d")]
        assert [(c.id, c.failed) for c in ctxm.model_tool_calls(events, THREAD)] == [("a", False), ("b", True)]

    def test_a_peek_whose_result_is_the_fixed_notice_is_flagged_unchecked_and_other_results_are_not(self) -> None:
        def result(text: str) -> dict[str, Any]:
            return {"content": [{"type": "text", "text": json.dumps({"hookSpecificOutput": {"additionalContext": text}})}]}

        events = [_item("mailbox_peek", ident="a", result=result("Nexus: mail could not be checked.")),
                  _item("mailbox_peek", ident="b", result=result("Nexus mailbox reference " + "a" * 64)),
                  _item("mailbox_peek", ident="c", result=result("Nexus: this engine cannot list mailbox references, so mail could not be checked.")),
                  _item("mailbox_peek", ident="d"),
                  # a thread whose identity a running process holds: no token, no request, so unchecked too (mail_peek.NOTICE_HELD)
                  _item("mailbox_peek", ident="e", result=result(
                      "Nexus: mail could not be checked: this thread's identity is held by pid 4101. It is taken up here when that process ends."))]
        assert [(c.id, c.unchecked) for c in ctxm.model_tool_calls(events, THREAD)] == [
            ("a", True), ("b", False), ("c", False), ("d", False), ("e", True)]

    def test_a_call_carries_the_times_of_its_started_and_completed_events_and_its_arguments(self) -> None:
        events = [_started("a", 5.0), _item("tuple_in", ident="a", at=6.5, arguments={"claimant": "i101"})]
        (call,) = ctxm.model_tool_calls(events, THREAD)
        assert (call.started_s, call.completed_s, call.arguments) == (5.0, 6.5, {"claimant": "i101"})

    def test_with_no_started_event_the_start_is_the_completion_less_the_duration_else_the_completion(self) -> None:
        timed, bare = ctxm.model_tool_calls([_item("tuple_in", ident="a", at=6.0, durationMs=1500), _item("tuple_ack", ident="b", at=7.0)], THREAD)
        assert (timed.started_s, bare.started_s) == (4.5, 7.0)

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

    def test_a_claim_and_ack_inside_the_spans_of_the_models_own_tool_calls_are_the_models(self) -> None:
        engine, clock, owner, msg = _setup()
        assert _peek(engine, owner) == [msg]  # the hook's read showed it first
        clock.step()
        _claim_and_ack(engine, clock, owner)  # in at 101, ack at 102
        handled = ctxm.who_handled(engine, [_call("tuple_in", 100.9, 101.1), _call("tuple_ack", 101.9, 102.1)])
        assert handled.ok and [tool for _, _, tool in handled.by_model] == ["tuple_in", "tuple_ack"]
        text = handled.describe(100.0)
        assert "tuple_in" in text and "tuple_ack" in text and "+2.0 s" in text and "the model" in text
        assert engine.mail[0].consumed  # gone from the pending list, and that is no failure

    def test_a_claim_with_no_tool_call_behind_it_is_the_hooks_and_fails(self) -> None:
        engine, _, owner, msg = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # what a hook that claimed would send
        handled = ctxm.who_handled(engine, [])
        assert not handled.ok and [m for m, _ in handled.unexplained] == [msg]
        text = handled.describe(100.0)
        assert "POST /v1/tuples/in" in text and "no model tool call explains" in text and msg[:12] in text

    @pytest.mark.parametrize("calls", [[_call("tuple_ack", 99.9, 100.1)], [_call("tuple_rd", 99.9, 100.1), _call("mailbox_peek", 99.9, 100.1)],
                                       [_call("tuple_nack", 99.9, 100.1)], [], [_call("memory_search", 99.9, 100.1)]])
    def test_a_claim_is_explained_only_by_a_tuple_in_call(self, calls: list[ModelCall]) -> None:
        engine, _, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)
        assert not ctxm.who_handled(engine, calls).ok

    @pytest.mark.parametrize("span", [(50.0, 60.0), (101.0, 102.0), (99.0, 99.5)])
    def test_a_tuple_in_call_outside_the_time_of_the_claim_does_not_explain_it(self, span: tuple[float, float]) -> None:
        engine, _, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # at 100
        assert not ctxm.who_handled(engine, [_call("tuple_in", *span)]).ok

    def test_a_claim_at_or_before_the_hooks_end_is_the_hooks_even_inside_a_calls_span(self) -> None:
        engine, _, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # at 100
        call = _call("tuple_in", 99.0, 101.0)
        assert ctxm.who_handled(engine, [call]).ok
        assert not ctxm.who_handled(engine, [ModelCall(call.tool, 99.0, 101.0, floor_s=100.0)]).ok  # the hook ended at 100

    def test_a_hook_claim_is_not_excused_by_the_models_own_later_claim_loop(self) -> None:
        """Defect SB1: the hook claims at 100 and never acks. The model then claims, acks and polls an empty box (a surplus
        ``tuple_in``). Counting calls explained all three touches; time puts the first before every call."""
        engine, clock, owner, msg = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # the hook's, at 100
        clock.step(5)
        _claim_and_ack(engine, clock, owner)  # the model's: in at 105, ack at 106
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # the empty poll, which touches nothing
        calls = [_call("tuple_in", 104.9, 105.1), _call("tuple_ack", 105.9, 106.1), _call("tuple_in", 106.9, 107.1)]
        handled = ctxm.who_handled(engine, calls)
        assert not handled.ok and [(m, t.at_s) for m, t in handled.unexplained] == [(msg, 100.0)] and len(handled.by_model) == 2

    def test_one_tool_call_explains_one_request_and_a_second_claim_is_the_hooks(self) -> None:
        engine, clock, owner, _ = _setup()
        engine.deliver("i101", "i900", "second")
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)
        clock.step()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], {**BOX, "claimant": "i101-b"})
        handled = ctxm.who_handled(engine, [_call("tuple_in", 99.5, 101.5)])
        assert not handled.ok and len(handled.by_model) == 1 and len(handled.unexplained) == 1

    def test_the_probe_claim_inp_has_no_tool_so_it_is_never_the_models(self) -> None:
        engine, _, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/inp", owner["identity_token"], BOX)
        assert not ctxm.who_handled(engine, [_call("tuple_in", 99.5, 100.5), _call("tuple_inp", 99.5, 100.5)]).ok

    def test_a_hand_back_and_a_renew_are_explained_by_their_own_tools(self) -> None:
        engine, clock, owner, _ = _setup()
        token = owner["identity_token"]
        claim = engine.handle("POST", "/v1/tuples/in", token, BOX)[1]
        body = {"claim_id": claim["claim_id"], "claimant": "i101"}
        for op, extra in (("renew", {"lease_s": 30}), ("release", {})):
            clock.step()
            engine.handle("POST", f"/v1/tuples/{op}", token, {**body, **extra})
        calls = [_call("tuple_in", 99.9, 100.1), _call("tuple_renew", 100.9, 101.1), _call("tuple_release", 101.9, 102.1)]
        assert ctxm.who_handled(engine, calls).ok
        assert not ctxm.who_handled(engine, calls[:2]).ok

    def test_a_call_whose_claimant_is_not_the_claimed_rows_does_not_explain_the_claim(self) -> None:
        """A hook claim as ``i101`` beside a model ``tuple_in`` for another claimant (and another subspace, and another claim id)."""
        engine, clock, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # at 100, claimant i101
        assert not ctxm.who_handled(engine, [_call("tuple_in", 99.9, 100.1, claimant="i999")]).ok
        assert not ctxm.who_handled(engine, [_call("tuple_in", 99.9, 100.1, subspace="mailbox/i999")]).ok
        assert ctxm.who_handled(engine, [_call("tuple_in", 99.9, 100.1, claimant="i101", subspace="mailbox/i101")]).ok
        assert ctxm.who_handled(engine, [_call("tuple_in", 99.9, 100.1)]).ok  # arguments the call left to the server's default
        clock.step()
        engine.handle("POST", "/v1/tuples/ack", owner["identity_token"], {"claim_id": engine.mail[0].claim_id, "claimant": "i101"})
        calls = [_call("tuple_in", 99.9, 100.1), _call("tuple_ack", 100.9, 101.1, claim_id="claim-other")]
        assert not ctxm.who_handled(engine, calls).ok
        assert ctxm.who_handled(engine, [calls[0], _call("tuple_ack", 100.9, 101.1, claim_id=engine.mail[0].claim_id)]).ok

    def test_since_leaves_out_what_came_before_it(self) -> None:
        engine, clock, owner, _ = _setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # an earlier prompt's
        clock.step(10)
        assert ctxm.who_handled(engine, [], since_s=clock.now).ok and not ctxm.who_handled(engine, []).ok
