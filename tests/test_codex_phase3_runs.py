# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v; scripts/codex/phase3_runs.py
# class: U
"""The RDR-268 Phase 3 harness's stand-in engines, oracles and check parts, with no model and no network.

Covers the stand-in engine (modes, mail, the hung state), the breaker oracle against hand-made traces (including the
vacuous ones that must fail), the lapse oracle, the sandbox-refusal classifier and fixture, the trust helper, and the turn
plumbing against a local fixture model. ``-m slow`` adds the real ``nx-mcp-codex`` and a real Codex turn on a fixture hook.
"""
from __future__ import annotations

import itertools

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from tests._settle import settle

if os.name == "nt":  # the harness drives POSIX Codex homes (pwd, process groups, ps)
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_ctx as ctxm  # noqa: E402
import phase3_engine as engine_mod  # noqa: E402
import phase3_fixture as fixture  # noqa: E402
import phase3_home as home  # noqa: E402
import phase3_lapse as lapse_mod  # noqa: E402
import phase3_model as model  # noqa: E402
import phase3_runs as runs  # noqa: E402
import phase3_runs_hook as hook_runs  # noqa: E402
import phase3_runs_write as write_runs  # noqa: E402
from phase3_lapse import ToolCall  # noqa: E402
from phase3_model import NotImplementedPart, PromptObservation, Status, Tier  # noqa: E402


_MINTS = itertools.count(1)


def _mint_body() -> dict[str, Any]:
    """Process evidence for one mint: a fresh session on a fresh pid, as the product's own mint carries (missing_evidence otherwise)."""
    n = next(_MINTS)
    return {"session_id": f"s-mint-{n}", "host": "host-a", "pid": 1000 + n, "started_at": 1000 + n,
            "proc_start": "2026-12-18T10:00:00Z"}


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def step(self, seconds: float) -> None:
        self.now += seconds


def _ctx(tmp_path: Path, **kwargs: object) -> ctxm.Ctx:
    sb = home.Sandbox(work=tmp_path / "work", codex=None)
    clock = FakeClock()
    return ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots={}, clock=clock, sleep=clock.step, **kwargs)  # type: ignore[arg-type]


# -- the breaker, with a fake clock --------------------------------------------------------------------------------------


class TestBreaker:
    def test_three_failures_open_it_for_sixty_seconds(self) -> None:
        clock = FakeClock()
        breaker = model.Breaker(clock=clock)
        for _ in range(2):
            assert breaker.allow()
            breaker.record(False)
        assert breaker.allow()  # two failures: still closed
        breaker.record(False)
        assert not breaker.allow()
        clock.step(59.9)
        assert not breaker.allow()
        clock.step(0.2)
        assert breaker.allow()  # reads again after 60 s

    def test_one_success_resets_the_count(self) -> None:
        breaker = model.Breaker(clock=FakeClock())
        for ok_read in (False, False, True, False, False):
            breaker.record(ok_read)
        assert breaker.allow()  # 2 consecutive failures after the reset, not 4

    def test_after_the_window_the_count_restarts_in_the_default_reading(self) -> None:
        clock = FakeClock()
        breaker = model.Breaker(clock=clock)
        for _ in range(3):
            breaker.record(False)
        clock.step(61)
        assert breaker.allow()
        breaker.record(False)
        assert breaker.allow()  # one failure after reopening is not three

    def test_after_the_window_one_failure_reopens_it_in_the_half_open_reading(self) -> None:
        clock = FakeClock()
        breaker = model.Breaker(clock=clock, half_open=True)
        for _ in range(3):
            breaker.record(False)
        clock.step(61)
        assert breaker.allow()
        breaker.record(False)
        assert not breaker.allow()


def _obs(at: float, latency: float | None = 1.5, status: str = "completed", engine: str = "hang", **kw: object) -> PromptObservation:
    kw.setdefault("attempts", 1 if engine in ("hang", "ok") else 0)
    kw.setdefault("notice", engine == "hang")
    return PromptObservation(at, latency, status, engine, **kw)  # type: ignore[arg-type]


def _skipped(at: float, engine: str = "hang", **kw: object) -> PromptObservation:
    return PromptObservation(at, 0.02, "completed", engine, attempts=0, notice=True, **kw)  # type: ignore[arg-type]


def _good_trace(*, half_open: bool = False) -> list[PromptObservation]:
    trace = [_obs(0, 0.4, engine="ok", notice=False),  # warm, healthy
             _obs(5), _obs(10), _obs(15),  # three hung reads: each ends at the deadline with the notice
             _skipped(20), _skipped(25, "ok", mail_pending=True),  # inside the window; the engine is back, the mail stays pending
             _skipped(70, "ok", mail_pending=True),  # 5 s before the window's end (opened at 15, 60 s): still skipped
             _obs(80)]  # past the window: a hung read
    if half_open:
        trace += [_skipped(85), _obs(145, 0.05, engine="ok", mail_pending=True, delivered=True, notice=False)]
    else:
        trace += [_obs(85), _obs(90, 0.05, engine="ok", mail_pending=True, delivered=True, notice=False)]
    return trace


class TestBreakerTrace:
    def test_a_trace_that_follows_the_rule_passes_and_names_the_reading(self) -> None:
        ok, why = model.verify_breaker_trace(_good_trace())
        assert ok, why
        assert "failure count resets" in why

    def test_the_half_open_reading_is_accepted_and_named(self) -> None:
        ok, why = model.verify_breaker_trace(_good_trace(half_open=True))
        assert ok, why
        assert "half-open" in why

    def test_a_trace_of_failed_hooks_that_never_ran_must_fail(self) -> None:
        """The vacuous case: six prompts whose hook never ran and reported nothing (0.0 s, failed) must not pass."""
        trace = [PromptObservation(float(i * 3), 0.0, "failed", ran=False) for i in range(6)]
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "ran no UserPromptSubmit hook" in why

    def test_failed_zero_second_hooks_with_no_engine_attempt_must_fail_even_if_they_ran(self) -> None:
        trace = [PromptObservation(float(i * 3), 0.0, "failed", ran=True) for i in range(6)]
        ok, why = model.verify_breaker_trace(trace)
        assert not ok

    def test_no_reported_duration_fails_and_is_never_read_as_zero(self) -> None:
        ok, why = model.verify_breaker_trace([_obs(0, None)])
        assert not ok and "no hook duration" in why

    def test_a_read_that_ends_at_the_hook_timeout_instead_of_the_deadline_fails(self) -> None:
        trace = _good_trace()
        trace[1] = _obs(5, 3.0, status="failed")
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "read outlived its deadline" in why

    def test_a_slow_hook_against_a_hung_engine_fails(self) -> None:
        trace = _good_trace()
        trace[2] = _obs(10, 2.4)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "1.5 s read deadline" in why

    def test_a_hung_read_that_returns_after_2_2_s_fails_on_a_1_5_s_deadline_and_1_9_s_passes(self) -> None:
        trace = _good_trace()
        trace[2] = _obs(10, 2.2)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "took 2.20 s against a 1.5 s read deadline" in why
        trace[2] = _obs(10, 1.9)
        assert model.verify_breaker_trace(trace)[0]

    def test_a_late_skipped_prompt_pins_the_window_and_a_trace_without_one_cannot(self) -> None:
        ok, why = model.verify_breaker_trace(_good_trace(), pin_within_s=6.0)  # window ends at 75; the skip at 70 is within 6 s of it
        assert ok, why
        early_only = [o for o in _good_trace() if o.at_s != 70]
        ok, why = model.verify_breaker_trace(early_only, pin_within_s=6.0)
        assert not ok and "no skipped prompt fell in the last 6 s of the 60 s window" in why
        assert model.verify_breaker_trace(early_only)[0]  # the pin is opt-in: the older traces still pass without it

    def test_a_window_shorter_than_the_decided_one_fails_at_the_late_probe(self) -> None:
        trace = _good_trace()
        trace[6] = _obs(70, 0.05, engine="ok", mail_pending=True, delivered=True, notice=False)  # the hook read at 55 s into a 60 s window
        ok, why = model.verify_breaker_trace(trace, pin_within_s=6.0)
        assert not ok and "breaker is open, yet the engine saw 1 connection" in why

    def test_an_attempt_after_the_read_deadline_fails(self) -> None:
        trace = _good_trace()
        trace[1] = _obs(5, 1.5, late_attempts=1)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "began after the 1.5 s read deadline" in why

    def test_a_missing_notice_fails(self) -> None:
        trace = _good_trace()
        trace[1] = _obs(5, 1.5, notice=False)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "notice" in why

    def test_an_engine_attempt_while_the_breaker_is_open_fails(self) -> None:
        trace = _good_trace()
        trace[4] = PromptObservation(20, 0.02, "completed", "hang", attempts=1, notice=True)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "breaker is open, yet the engine saw 1 connection" in why

    def test_a_slow_skipped_prompt_fails(self) -> None:
        trace = _good_trace()
        trace[4] = PromptObservation(20, 1.4, "completed", "hang", attempts=0, notice=True)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "the read must be skipped" in why

    def test_delivery_while_the_breaker_is_open_fails(self) -> None:
        trace = _good_trace()
        trace[5] = _skipped(25, "ok", mail_pending=True, delivered=True)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "pending mail was delivered" in why

    def test_a_healthy_read_that_does_not_deliver_pending_mail_fails(self) -> None:
        trace = _good_trace()
        trace[-1] = _obs(90, 0.05, engine="ok", mail_pending=True, delivered=False, notice=False)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "reference did not reach the model" in why

    def test_a_breaker_that_keeps_reading_after_three_failures_fails(self) -> None:
        ok, why = model.verify_breaker_trace([_obs(i * 5.0) for i in range(6)])
        assert not ok and "breaker is open, yet" in why  # prompt 3 should have been skipped

    def test_a_trace_too_short_to_open_the_breaker_fails(self) -> None:
        ok, why = model.verify_breaker_trace([_obs(0), _obs(5)])
        assert not ok and "never opened" in why

    def test_a_trace_that_stops_before_the_window_ends_fails(self) -> None:
        ok, why = model.verify_breaker_trace(_good_trace()[:6])
        assert not ok and "after the 60 s window" in why

    def test_a_read_attempt_with_no_engine_connection_fails(self) -> None:
        trace = _good_trace()
        trace[1] = _obs(5, 1.5, attempts=0)
        ok, why = model.verify_breaker_trace(trace)
        assert not ok and "saw no connection" in why

    def test_the_timings_are_parameters(self) -> None:
        trace = [_obs(0, 0.4, engine="ok", notice=False), _obs(2, 1.0), _skipped(4), _obs(9, 1.0)]
        ok, why = model.verify_breaker_trace(trace, read_deadline_s=1.0, failures=1, skip_s=5.0)
        assert ok, why


# -- the stand-in engine -------------------------------------------------------------------------------------------------

LIFE = 10.0
LOG_LAPSED = "event='identity_token_lapsed' level='warning' identity='i101'\n"
LOG_RECOVERED = LOG_LAPSED + "event='identity_lapse_recovered' level='info' identity='i101'\n"
OK_CALL = ToolCall(True, '{"tuple_id": "t-1", "from": "i101"}')
TYPED_ERROR = ToolCall(False, '{"error": "No active MCP session identity. Check tuple_subscriptions"}')


class TestEngineModes:
    def test_a_hung_engine_records_the_request_and_holds_it_with_no_answer(self) -> None:
        clock = FakeClock()
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
        engine.mode = "hang"
        clock.step(3.0)
        assert engine.handle("POST", "/v1/identity", None, _mint_body()) == (engine_mod.HELD, {})
        assert [(r.at_s, r.path) for r in engine.requests] == [(3.0, "/v1/identity")] and not engine.issued

    def test_attempts_since_selects_the_window(self) -> None:
        clock = FakeClock()
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
        for at in (1.0, 2.0, 3.0):
            clock.now = at
            engine.handle("GET", "/v1/x", None)
        assert [r.at_s for r in engine.attempts_since(1.5, 3.0)] == [2.0]

    def test_over_a_socket_a_hung_request_gets_no_answer_and_is_released_by_leaving_hang(self) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0) as engine:
            engine.mode = "hang"
            req = urllib.request.Request(f"http://127.0.0.1:{engine.port}/v1/identity", data=json.dumps(_mint_body()).encode(), method="POST")
            with pytest.raises(Exception):  # noqa: B017,PT011  (a timeout or a closed connection, never an answer)
                urllib.request.urlopen(req, timeout=0.6)
            assert engine.requests and engine.requests[0].path == "/v1/identity"  # the connection reached it
            engine.mode = "ok"
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200

    def test_each_mint_after_the_first_is_a_new_identity_and_a_bind_keeps_its_own(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        first = engine.handle("POST", "/v1/identity", None, _mint_body())[1]
        second_evidence = _mint_body()
        second = engine.handle("POST", "/v1/identity", None, second_evidence)[1]
        again = engine.handle("POST", "/v1/identity/i102/bind", None, {"event": "start", "expected_generation": 1, **second_evidence})[1]
        assert (first["id"], second["id"], again["id"]) == ("i101", "i102", "i102")

    def test_mail_a_peer_sends_is_held_for_its_recipient_and_a_peek_does_not_consume_it(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        a = engine.handle("POST", "/v1/identity", None, _mint_body())[1]
        b = engine.handle("POST", "/v1/identity", None, _mint_body())[1]
        body = {"subspace": "mailbox/i101", "keys": {"to": "i101"}, "body": "hi"}
        _, sent = engine.handle("POST", "/v1/tuples/out", b["identity_token"], body)
        assert [m.id for m in engine.pending("i101")] == [sent["id"]] and engine.mail[0].sender == "i102"
        _, read = engine.handle("POST", engine_mod.PEEK_ROUTE, a["identity_token"], {})
        assert [i["id"] for i in read["messages"]] == [sent["id"]] and engine.pending("i101")  # still pending

    def test_the_recipient_is_keys_to_then_the_subspace_tail(self) -> None:
        assert engine_mod.recipient_of({"subspace": "mailbox/i9", "keys": {"to": "i102"}}) == "i102"
        assert engine_mod.recipient_of({"subspace": "mailbox/i102"}) == "i102"
        assert engine_mod.recipient_of({"unknown": "x"}) == "" and engine_mod.recipient_of(None) == ""

    def test_a_route_the_stand_in_does_not_serve_is_listed_not_guessed(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        assert engine.handle("POST", "/v1/some/new/route", None, {})[0] == 404 and engine.unrouted == ["POST /v1/some/new/route"]

    def test_down_is_a_mode_and_the_old_flag_still_works(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        engine.down = True
        assert engine.mode == "down" and engine.handle("POST", "/v1/tuples/out", None, {})[0] == 503
        engine.down = False
        assert engine.mode == "ok"

    def test_a_silent_listener_logs_each_accepted_connection(self) -> None:
        import socket  # noqa: PLC0415
        with engine_mod.SilentListener() as listener:
            with socket.create_connection(("127.0.0.1", listener.port), timeout=2):
                settle(lambda: not listener.accepted, 3.0, interval=0.05, what="the accepted connection")
        assert len(listener.accepted) == 1


class TestWriteAllowance:
    def test_the_allowance_is_only_for_a_running_stand_in_and_names_its_port(self) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE) as engine:
            env = engine_mod.allow_write_env(engine)
            assert str(engine.port) in env["NX_ALLOW_PROD_WRITE"] and "127.0.0.1" in env["NX_ALLOW_PROD_WRITE"]
        for not_a_stand_in in (8080, "127.0.0.1:80", object(), engine_mod.StubIdentityEngine(life_s=1)):  # the last never started
            with pytest.raises((TypeError, AttributeError)):
                engine_mod.allow_write_env(not_a_stand_in)  # type: ignore[arg-type]

    def test_a_server_environment_carries_the_allowance_only_through_a_stand_in(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path)
        assert "NX_ALLOW_PROD_WRITE" not in ctx.server_env("stub", 1234) and "NX_ALLOW_PROD_WRITE" not in ctx.server_env()
        with engine_mod.StubIdentityEngine(life_s=LIFE) as engine:
            env = ctx.engine_server_env(engine)
            assert env["NX_SERVICE_PORT"] == str(engine.port) and env["NX_SERVICE_HOST"] == "127.0.0.1" and "NX_ALLOW_PROD_WRITE" in env

    def test_the_nexus_server_config_carries_only_the_engine_keys_and_parses(self, tmp_path: Path) -> None:
        import tomllib  # noqa: PLC0415
        with engine_mod.StubIdentityEngine(life_s=LIFE) as engine:
            cfg = ctxm.nexus_server_config("/x/nx-mcp-codex", _ctx(tmp_path).engine_server_env(engine))
        parsed = tomllib.loads(cfg)["mcp_servers"]["nexus"]
        assert parsed["command"] == "/x/nx-mcp-codex" and parsed["env"]["NX_SERVICE_HOST"] == "127.0.0.1"
        assert "PATH" not in parsed["env"] and "CODEX_HOME" not in parsed["env"]


# -- the lapsed lease (nexus-c6t9v.3.10) -----------------------------------------------------------------------------------



def _bound(engine: engine_mod.StubIdentityEngine, clock: FakeClock) -> dict[str, Any]:
    """What the server does on its thread's first call: look the session up, mint an identity, send under its token.
    Returns the process evidence the mint named, which the same process names again when it binds."""
    assert engine.handle("GET", "/v1/identity/sessions/s", None)[0] == 404
    evidence = _mint_body()
    code, view = engine.handle("POST", "/v1/identity", None, {"bind": evidence})
    assert code == 200
    clock.step(0.5)
    assert engine.handle("POST", "/v1/tuples/out", view["identity_token"], {})[0] == 200
    return evidence


def _lapse(engine: engine_mod.StubIdentityEngine, clock: FakeClock) -> float:
    """Let the first token expire (the engine's clock, no sleep); the instant of the call that follows."""
    clock.step(LIFE + 0.6)
    return clock()


def _lapse_trace(*, recover: bool = True, down: bool = False, stale: bool = False, token_less: bool = False, mint: bool = False,
           early: bool = False, log: str | None = None, baseline: ToolCall = OK_CALL, outcome: ToolCall | None = None,
           ) -> tuple[bool, str]:
    clock = FakeClock()
    engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
    evidence = _bound(engine, clock)
    old = engine.issued[0].token
    if early:
        clock.step(0.1)
    call_at = clock() if early else _lapse(engine, clock)
    engine.down = down
    if mint:
        engine.handle("POST", "/v1/identity", None, {"bind": _mint_body()})
    if recover and not down:
        _, view = engine.handle("POST", "/v1/identity/i101/bind", None, {"event": "start", "expected_generation": 1, **evidence})
        engine.handle("POST", "/v1/tuples/out", old if stale else None if token_less else view["identity_token"], {})
    elif down:
        if stale:
            engine.handle("POST", "/v1/tuples/out", old, {})
    return lapse_mod.verify_lapse_trace(
        engine.requests, engine.issued, call_at_s=call_at, baseline=baseline, engine_down=down,
        outcome=outcome or (TYPED_ERROR if down else OK_CALL),
        log=log if log is not None else (LOG_LAPSED if down else LOG_RECOVERED))


class TestStubIdentityEngine:
    def test_a_bind_answers_a_token_with_the_set_life_and_the_same_identity(self) -> None:
        clock = FakeClock()
        engine = engine_mod.StubIdentityEngine(life_s=7.0, clock=clock)
        evidence = _mint_body()
        _, first = engine.handle("POST", "/v1/identity", None, {"thread": "T-life", **evidence})
        _, again = engine.handle("POST", "/v1/identity/i101/bind", None,
                                 {"event": "start", "thread": "T-life", "expected_generation": 1, **evidence})
        assert first["identity_token_expires_in_seconds"] == 7.0 and first["id"] == again["id"] == "i101"
        assert first["identity_token"] != again["identity_token"] and first["generation"] == again["generation"] == 1

    def test_the_tuple_verbs_answer_in_the_engines_wire_shape_and_rd_has_no_owner(self) -> None:
        """``TupleHandler``: rd answers ``tuples`` (and for a descending read ``order`` and ``limit``), in answers ``tuple`` and
        ``claim_id``; the client sends rd with no identity token, so an unowned rd selects by subspace and key pattern only."""
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        owner, other = (engine.handle("POST", "/v1/identity", None, _mint_body())[1] for _ in range(2))
        assert owner["id"] == "i101"
        first, second = engine.deliver("i101", "i900", "one"), engine.deliver("i101", "i900", "two")
        spec = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}}
        code, read = engine.handle("POST", "/v1/tuples/rd", None, {**spec, "n": 5})
        assert code == 200 and set(read) == {"tuples"} and [t["id"] for t in read["tuples"]] == [first, second]
        _, newest = engine.handle("POST", "/v1/tuples/rd", None, {**spec, "n": 1, "order": "desc"})
        assert newest == {"tuples": [read["tuples"][1]], "order": "desc", "limit": 1}
        assert engine.handle("POST", "/v1/tuples/rd", None, {"subspace": "mailbox/i404", "keys_pattern": {"to": "i404"}})[1] == {"tuples": []}
        want = {**spec, "claimant": "i101", "lease_s": 30}
        refused = engine.handle("POST", "/v1/tuples/in", other["identity_token"], want)  # a claim is the owner's, IdentityFence 403
        assert refused[0] == 403 and refused[1]["error"] == "not_owner"
        _, claim = engine.handle("POST", "/v1/tuples/in", owner["identity_token"], want)
        assert claim["tuple"]["id"] == first and claim["claim_id"]

    def test_the_engine_refuses_an_expired_token_once_the_clock_passes_its_life(self) -> None:
        clock = FakeClock()
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
        token = engine.handle("POST", "/v1/identity", None, _mint_body())[1]["identity_token"]
        clock.step(LIFE - 0.1)
        assert engine.handle("POST", "/v1/tuples/out", token, {})[0] == 200
        clock.step(0.1)
        assert engine.handle("POST", "/v1/tuples/out", token, {}) == (401, {"error": "unauthorized"})

    def test_an_unknown_token_is_refused_too(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        assert engine.handle("POST", "/v1/tuples/out", "never-issued", {}) == (401, {"error": "unauthorized"})

    def test_down_answers_503_on_the_identity_and_tuple_routes_and_still_records_the_request(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        engine.down = True
        assert engine.handle("POST", "/v1/tuples/out", None, {})[0] == 503
        assert engine.handle("GET", "/v1/vectors/stats", None)[0] == 404
        assert [r.is_send for r in engine.requests] == [True, False]

    def test_requests_carry_the_bind_event_and_the_token(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock())
        engine.handle("POST", "/v1/identity/i101/bind", None, {"event": "start", "expected_generation": 1})
        assert engine.requests[0].event == "start" and engine.requests[0].binds("i101") and not engine.requests[0].is_create

    def test_over_a_socket_the_header_reaches_the_engine_and_the_answer_is_json(self) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE) as engine:
            req = urllib.request.Request(f"http://127.0.0.1:{engine.port}/v1/identity", data=json.dumps({"bind": _mint_body()}).encode(), method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                token = json.load(resp)["identity_token"]
            send = urllib.request.Request(f"http://127.0.0.1:{engine.port}/v1/tuples/out", data=b"{}", method="POST",
                                          headers={lapse_mod.IDENTITY_TOKEN_HEADER: token})
            with urllib.request.urlopen(send, timeout=5) as resp:
                assert resp.status == 200
        assert [r.token for r in engine.requests] == [None, token]


class TestLapseTrace:
    def test_a_server_that_takes_the_identity_up_again_passes(self) -> None:
        ok, why = _lapse_trace()
        assert ok, why
        assert "i101 taken up again" in why

    def test_a_send_on_the_lapsed_token_fails(self) -> None:
        ok, why = _lapse_trace(stale=True)
        assert not ok and "stale token" in why

    def test_a_send_with_no_token_after_the_lapse_fails(self) -> None:
        ok, why = _lapse_trace(token_less=True)
        assert not ok and "no token" in why

    def test_no_start_bind_fails(self) -> None:
        ok, why = _lapse_trace(recover=False)
        assert not ok and "did not take i101 up again" in why

    def test_a_second_identity_after_the_lapse_fails(self) -> None:
        ok, why = _lapse_trace(mint=True)
        assert not ok and "second identity" in why

    def test_a_call_before_the_lapse_proves_nothing_and_fails(self) -> None:
        ok, why = _lapse_trace(early=True)
        assert not ok and "nothing was lapsed" in why

    def test_a_failed_baseline_fails(self) -> None:
        ok, why = _lapse_trace(baseline=TYPED_ERROR)
        assert not ok and "before the lapse failed" in why

    def test_a_silent_lapse_fails(self) -> None:
        ok, why = _lapse_trace(log="event='mcp_tool_call'\n")
        assert not ok and lapse_mod.LAPSED_EVENT in why

    def test_a_recovery_missing_from_the_log_fails(self) -> None:
        ok, why = _lapse_trace(log=LOG_LAPSED)
        assert not ok and lapse_mod.RECOVERED_EVENT in why

    def test_a_failed_call_after_a_recovery_fails(self) -> None:
        ok, why = _lapse_trace(outcome=TYPED_ERROR)
        assert not ok and "the call failed" in why

    def test_no_identity_ever_bound_fails(self) -> None:
        ok, why = lapse_mod.verify_lapse_trace([], [], call_at_s=20.0, baseline=OK_CALL, outcome=OK_CALL, engine_down=False, log="")
        assert not ok and "no lease to lapse" in why

    def test_a_request_with_a_token_the_engine_never_issued_fails(self) -> None:
        clock = FakeClock()
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
        _bound(engine, clock)
        call_at = _lapse(engine, clock)
        engine.handle("POST", "/v1/tuples/out", "forged", {})
        ok, why = lapse_mod.verify_lapse_trace(engine.requests, engine.issued, call_at_s=call_at, baseline=OK_CALL,
                                           outcome=OK_CALL, engine_down=False, log=LOG_RECOVERED)
        assert not ok and "never issued" in why

    def test_engine_down_and_failed_closed_passes(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False)
        assert ok, why
        assert "failed closed" in why

    def test_engine_down_but_a_send_still_went_out_fails(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False, stale=True)
        assert not ok and ("stale" in why or "acted without a live identity" in why)

    def test_engine_down_and_the_call_succeeds_fails(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False, outcome=OK_CALL)
        assert not ok and "succeeded without a live identity" in why

    def test_engine_down_with_an_untyped_error_fails(self) -> None:
        ok, why = _lapse_trace(down=True, recover=False, outcome=ToolCall(False, "boom"))
        assert not ok and "typed identity error" in why



class TestLapsedLeaseCheck:
    def test_without_nx_mcp_codex_the_check_fails_instead_of_skipping(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = _ctx(tmp_path, table=None)
        monkeypatch.setattr(ctx.sb, "which", lambda name: None)
        hook_runs.check_lapsed_lease(ctx)
        by_id = {r.id: r for r in ctx.results}
        assert by_id["lapsed-lease"].status == Status.FAIL and "examined nothing" in by_id["lapsed-lease"].reason
        assert by_id["lapsed-lease:engine-down"].status == Status.FAIL
        assert by_id["lapsed-lease:turn"].status == Status.SKIP and by_id["lapsed-lease:turn"].implemented is False

    def test_the_lease_life_defaults_to_ten_seconds(self) -> None:
        assert ctxm.LEASE_LIFE_S == 10.0

    @pytest.mark.slow
    @pytest.mark.skipif(os.name == "nt", reason="uses the POSIX console script of the installed server")
    def test_the_real_server_lapses_and_recovers_and_fails_closed(self, tmp_path: Path) -> None:
        """The real ``nx-mcp-codex`` of this tree against the stand-in engine, in real time (about 8 s a run)."""
        exe = Path(sys.executable).parent / "nx-mcp-codex"
        assert exe.exists(), f"{exe} missing: the check would examine nothing (uv sync)"
        ctx = _ctx(tmp_path, lease_life_s=7.0)
        ctx.clock = time.monotonic  # type: ignore[assignment]
        ctx.sleep = time.sleep
        ctx.sb.bin_dirs.append(exe.parent)
        for down in (False, True):
            ok, why = hook_runs.lapse_run(ctx, engine_down=down)
            assert ok, why

    @pytest.mark.slow
    @pytest.mark.skipif(os.name == "nt", reason="uses the POSIX console script of the installed server")
    def test_the_real_server_reaches_a_hung_stand_in_and_a_silent_port_when_called_as_a_thread(self, tmp_path: Path) -> None:
        """With ``_meta.threadId`` a call goes to the engine path: the hung engine records the request (the earlier direct call
        without it never connected, so the three states looked alike)."""
        exe = Path(sys.executable).parent / "nx-mcp-codex"
        assert exe.exists(), f"{exe} missing (uv sync)"
        ctx = _ctx(tmp_path)
        ctx.clock = time.monotonic  # type: ignore[assignment]
        ctx.sb.bin_dirs.append(exe.parent)
        with engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=3.0) as engine:
            engine.mode = "hang"
            with ctx.start_mcp(ctx.engine_server_env(engine)) as mcp:
                mcp.initialize()
                mcp.call_async("tuple_subscriptions", meta=runs.THREAD_META)
                settle(lambda: not engine.requests, 8.0, interval=0.1, what="the server's request to the engine")
                answered = mcp.request("tools/list", timeout=5)  # still responsive while the call is stuck
        assert engine.requests and engine.requests[0].method in ("GET", "POST") and answered["tools"]


class _ToolCallApp:
    """The ``mcpServer/tool/call`` of a Codex app server, served by a bare stdio server: what ``explicit_read`` calls."""

    def __init__(self, mcp: Any) -> None:
        self.mcp = mcp

    def rpc(self, method: str, params: dict[str, Any], seconds: float = 60) -> dict[str, Any]:
        assert method == "mcpServer/tool/call" and params["server"] == "nexus"
        return self.mcp.reply(self.mcp.call_async(params["tool"], params["arguments"], meta={"threadId": params["threadId"]}), seconds)


class TestExplicitReadOverTheRealServer:
    @pytest.mark.slow
    @pytest.mark.skipif(os.name == "nt", reason="uses the POSIX console script of the installed server")
    def test_the_three_explicit_calls_read_claim_and_ack_against_the_stand_in_engine(self, tmp_path: Path) -> None:
        """``explicit_read``'s ``tuple_rd``, ``tuple_in`` and ``tuple_ack`` through the real ``nx-mcp-codex`` of this tree, which
        reads the engine's ``tuples`` and ``tuple`` answers and sends ``rd`` with no identity token (nexus-c6t9v.3.5)."""
        exe = Path(sys.executable).parent / "nx-mcp-codex"
        assert exe.exists(), f"{exe} missing: the check would examine nothing (uv sync)"
        ctx = _ctx(tmp_path)
        ctx.clock = time.monotonic  # type: ignore[assignment]
        ctx.sb.bin_dirs.append(exe.parent)
        with engine_mod.StubIdentityEngine(life_s=LIFE) as engine, ctx.start_mcp(ctx.engine_server_env(engine)) as mcp:
            mcp.initialize()
            app = _ToolCallApp(mcp)
            mcp.reply(mcp.call_async("mailbox_send", {"to": "i999", "body": "bind"}, meta=runs.THREAD_META), 30)
            who = str(engine.mail[-1].sender)
            report = runs.explicit_read(app, runs.THREAD_META["threadId"], engine, who)
            assert [m.state for m in engine.mail if m.to == who] == ["acked"]


# -- rejected writes -----------------------------------------------------------------------------------------------------


def _done(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, out, err)


class TestSandboxRefusal:
    def test_only_the_sandboxs_own_words_with_a_nonzero_exit_count_as_a_refusal(self) -> None:
        assert write_runs.classify(_done(1, err="sh: x: Operation not permitted"), False) == "refused"
        assert write_runs.classify(_done(1, err="! [remote rejected] remote unpack failed: unable to create temporary object"), False) == "refused"

    def test_a_nonzero_exit_for_another_reason_is_other_not_a_refusal(self) -> None:
        assert write_runs.classify(_done(1, err="error: unknown profile :nonsense"), False) == "other"
        assert write_runs.classify(_done(128, err="Please tell me who you are."), False) == "other"
        assert write_runs.classify(_done(0), False) == "other"  # a clean exit that changed nothing proves nothing either

    def test_a_changed_state_is_landed_whatever_the_exit_says(self) -> None:
        assert write_runs.classify(_done(1, err="Operation not permitted"), True) == "landed"

    def test_the_fixture_is_a_real_linked_worktree_with_an_unpushed_commit(self, tmp_path: Path) -> None:
        primary, origin, worktree = write_runs.build_fixture(tmp_path / "fx")
        assert write_runs.git(["rev-parse", "--git-dir"], worktree).stdout.strip().endswith(f"worktrees/{worktree.name}")
        assert write_runs.git(["rev-parse", "HEAD"], primary).stdout != write_runs.git(["rev-parse", "develop"], origin).stdout  # unpushed
        assert write_runs.git(["push", "origin", "develop"], primary).returncode == 0  # a plain push alone has something to push

    def test_the_git_identity_is_in_the_sandboxed_environment(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = _ctx(tmp_path)
        seen: dict[str, object] = {}

        def fake(*args: str, **kw: object) -> subprocess.CompletedProcess[str]:
            seen.update(kw)
            return _done(0)
        monkeypatch.setattr(ctx.sb, "run_codex", fake)
        write_runs.sandboxed(ctx, ":workspace", tmp_path, "true")
        assert seen["env_extra"]["GIT_AUTHOR_NAME"] and seen["env_extra"]["GIT_COMMITTER_EMAIL"]  # type: ignore[index]

    def _run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behave) -> ctxm.Result:  # type: ignore[no-untyped-def]
        ctx = _ctx(tmp_path, primary_parent=tmp_path / "primaries")
        (tmp_path / "primaries").mkdir()
        monkeypatch.setattr(write_runs, "sandboxed", lambda c, profile, cwd, cmd: behave(profile, cmd))
        monkeypatch.setattr(write_runs, "temp_roots", lambda: set())  # pytest's tmp_path is under a temp root; the guard has its own test
        write_runs.check_rejected_write(ctx)
        return next(r for r in ctx.results if r.id == "rejected-write:sandbox")

    def test_a_primary_under_a_temp_root_is_skipped_not_passed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = _ctx(tmp_path, primary_parent=tmp_path)
        monkeypatch.setattr(write_runs, "temp_roots", lambda: {tmp_path.resolve()})
        write_runs.check_rejected_write(ctx)
        result = next(r for r in ctx.results if r.id == "rejected-write:sandbox")
        assert result.status == Status.SKIP and "temp directory" in result.reason

    def test_a_sandbox_that_refuses_everything_fails_the_control(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        result = self._run(tmp_path, monkeypatch, lambda profile, cmd: _done(1, err="Operation not permitted"))
        assert result.status == Status.FAIL and "control" in result.reason

    def test_a_sandbox_that_fails_for_another_reason_is_not_a_refusal(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        result = self._run(tmp_path, monkeypatch, lambda profile, cmd: _done(128, err="fatal: unable to auto-detect email address"))
        assert result.status == Status.FAIL and "other" in result.reason

    def test_a_sandbox_that_lets_the_primary_edit_through_fails(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def behave(profile: str, cmd: str) -> subprocess.CompletedProcess[str]:
            if "/primary/README" in cmd:
                subprocess.run(["sh", "-c", cmd], check=False)
                return _done(0)
            if profile == ":workspace" and "worktree/README" in cmd:
                subprocess.run(["sh", "-c", cmd], check=False)
                return _done(0)
            return _done(1, err="Operation not permitted")
        result = self._run(tmp_path, monkeypatch, behave)
        assert result.status == Status.FAIL and "landed" in result.reason

    def test_a_sandbox_that_refuses_the_primary_and_allows_the_worktree_passes(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def behave(profile: str, cmd: str) -> subprocess.CompletedProcess[str]:
            if profile == ":workspace" and "/worktree/README" in cmd:
                subprocess.run(["sh", "-c", cmd], check=False)
                return _done(0)
            return _done(1, err="Operation not permitted" if "push" not in cmd else "remote unpack failed")
        result = self._run(tmp_path, monkeypatch, behave)
        assert result.status == Status.PASS, result.reason
        assert {"Operation not permitted", "remote unpack failed"} <= set(write_runs.STOP_SIGNATURES)

    def test_the_cells_with_their_stderr_are_recorded_for_the_report(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = _ctx(tmp_path, primary_parent=tmp_path / "primaries")
        (tmp_path / "primaries").mkdir()
        monkeypatch.setattr(write_runs, "sandboxed", lambda c, p, cwd, cmd: _done(1, err="Operation not permitted"))
        monkeypatch.setattr(write_runs, "temp_roots", lambda: set())
        write_runs.check_rejected_write(ctx)
        cells = ctx.extras["rejected_write_cells"]
        assert {c["profile"] for c in cells} == {":read-only", ":workspace"} and all("stderr" in c and "outcome" in c for c in cells)


# -- turn plumbing -------------------------------------------------------------------------------------------------------


class TestPromptRecord:
    def test_a_missing_duration_is_none_never_zero(self) -> None:
        p = ctxm.Prompt("t", 1.0, "completed", {"status": "completed"}, None, 3.0, "")
        assert p.latency_s is None and p.window == (3.0, 3.0)

    def test_the_window_comes_from_the_start_event_or_the_duration(self) -> None:
        with_start = ctxm.Prompt("t", 1.0, "completed", {"durationMs": 1500, "status": "completed"}, 2.0, 3.5, "")
        no_start = ctxm.Prompt("t", 1.0, "completed", {"durationMs": 1500, "status": "completed"}, None, 3.5, "")
        assert with_start.latency_s == 1.5 and with_start.window == (2.0, 3.5) and no_start.window == (2.0, 3.5)

    def test_no_hook_reads_as_status_missing(self) -> None:
        assert ctxm.Prompt("t", 0.0, "completed", None, None, None, "").hook_status == "missing"


class TestDeliveryHelpers:
    def _prompt(self, text: str) -> ctxm.Prompt:
        return ctxm.Prompt("t", 0.0, "completed", {"status": "completed", "durationMs": 10}, None, 0.0, text)

    def test_a_delivered_reference_passes(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=1, clock=FakeClock())
        ctxm.expect_delivery(engine, self._prompt("see t-3 from i102"), "t-3", "x")

    def test_a_missing_reference_after_an_unserved_read_is_not_implemented_not_a_fail(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=1, clock=FakeClock())
        engine.unrouted.append("POST /v1/tuples/owner-read")
        with pytest.raises(NotImplementedPart, match="does not serve"):
            ctxm.expect_delivery(engine, self._prompt("nothing"), "t-3", "x")

    def test_a_catalog_request_in_the_window_does_not_excuse_a_missing_reference(self) -> None:
        """The server's own catalog and vector calls in a prompt's window cannot have carried mail, so a stand-in gap on one of
        those routes is not a reason to skip the mail check."""
        engine = engine_mod.StubIdentityEngine(life_s=1, clock=FakeClock())
        engine.unrouted.append("POST /v1/catalog/resolve_many")
        with pytest.raises(AssertionError, match="never reached the model"):
            ctxm.expect_delivery(engine, self._prompt("nothing"), "t-3", "x")

    def test_a_missing_reference_after_a_served_read_is_a_failure(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=1, clock=FakeClock())
        with pytest.raises(AssertionError, match="never reached the model"):
            ctxm.expect_delivery(engine, self._prompt("nothing"), "t-3", "x")

    def test_the_codex_identity_is_the_first_one_minted_and_absent_is_not_implemented(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=1, clock=FakeClock())
        with pytest.raises(NotImplementedPart):
            ctxm.codex_identity(engine)
        engine.handle("POST", "/v1/identity", None, _mint_body())
        assert ctxm.codex_identity(engine) == "i101"


class TestTrust:
    HOOKS = [{"key": "plugin:probe:hooks.json:user_prompt_submit:0:0", "currentHash": "sha256:aaa/sha256:bbb"}]

    def test_the_trust_block_carries_the_exact_declaration_and_content_hashes_per_key(self) -> None:
        import tomllib  # noqa: PLC0415
        state = tomllib.loads(ctxm.trust_block(self.HOOKS))["hooks"]["state"]
        assert state["plugin:probe:hooks.json:user_prompt_submit:0:0"] == {"trusted_hash": "sha256:aaa", "trusted_content_hash": "sha256:bbb"}

    def test_a_build_that_lists_no_hook_skips_instead_of_trusting_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = _ctx(tmp_path)

        class App:
            def __enter__(self) -> App:
                return self

            def __exit__(self, *a: object) -> None:
                return None

            def rpc(self, *a: object, **k: object) -> dict[str, list]:
                return {"data": []}
        monkeypatch.setattr(ctx, "app", lambda sb=None, *x: App())
        with pytest.raises(model.Skip, match="no plugin hook"):
            ctxm.trust_hooks(ctx, ctx.sb)

    def test_a_hook_that_stays_untrusted_after_the_trust_write_is_an_error_not_a_pass(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = _ctx(tmp_path)
        listing = {"data": [{"hooks": [{"source": "plugin", "eventName": "userPromptSubmit", "trustStatus": "untrusted", **self.HOOKS[0]}]}]}

        class App:
            def __enter__(self) -> App:
                return self

            def __exit__(self, *a: object) -> None:
                return None

            def rpc(self, *a: object, **k: object) -> dict:
                return listing
        monkeypatch.setattr(ctx, "app", lambda sb=None, *x: App())
        with pytest.raises(home.HomeError, match="did not enable"):
            ctxm.trust_hooks(ctx, ctx.sb)


class TestFixtureModel:
    def test_it_answers_a_response_and_keeps_the_input(self) -> None:
        with fixture.FixtureModel() as m:
            req = urllib.request.Request(f"http://127.0.0.1:{m.port}/v1/responses", method="POST",
                                         data=json.dumps({"model": "x", "input": [{"text": "RDR268 marker"}]}).encode())
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = resp.read().decode()
            assert "response.completed" in body and len(m) == 1 and "RDR268 marker" in m.inputs_since(0) and m.inputs_since(1) == ""

    def test_its_config_points_codex_at_loopback_only(self) -> None:
        import tomllib  # noqa: PLC0415
        with fixture.FixtureModel() as m:
            cfg = tomllib.loads(m.config())
        assert cfg["model_provider"] == "fixture" and cfg["model_providers"]["fixture"]["base_url"].startswith("http://127.0.0.1:")


def _find_codex() -> Path | None:
    return home.locate_codex(None)


@pytest.mark.slow
@pytest.mark.skipif(_find_codex() is None, reason="needs a codex binary")
def test_a_turn_on_a_fixture_command_hook_runs_end_to_end_with_trust_and_the_local_model(tmp_path: Path) -> None:
    """The turn plumbing against real Codex with no model and no credential: a fixture plugin's command hook is trusted by exact
    hash, a prompt runs against the local fixture model, and the record carries the hook's own status and duration."""
    codex = _find_codex()
    sb = home.Sandbox.create(codex, base=tmp_path)
    try:
        market = runs.write_fixture_marketplace(tmp_path / "fixture-market")
        roots = sb.install(runs.marketplace_of(market), plugins=["probe"])
        ctx = ctxm.Ctx(sb=sb, caps=home.Capabilities(), roots=roots, source=runs.marketplace_of(market))
        with ctx.turn_session("fx") as session:
            prompt = session.prompt("say ok")
        assert prompt.turn_status == "completed" and prompt.hook is not None and prompt.hook_status == "completed"
        assert prompt.latency_s is not None and "say ok" in prompt.model_input
    finally:
        sb.cleanup()
