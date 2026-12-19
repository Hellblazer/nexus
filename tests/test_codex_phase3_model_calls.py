# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.3.5; scripts/codex/phase3_requests.py; scripts/codex/phase3_runs_hook.py; scripts/codex/phase3_runs.py
# class: U
"""The turn parts that a real model's own tool calls must not fail, run against the fixture server (RDR-268 Steps 14 and 17).

The fixture model offers Codex no tools, so each test plays the model: after the prompt it sends the engine request a tool call would
and records the tool call Codex would report, with the time span the request went out in (``TurnSession.tool_calls`` and the prompt's own).
"""
from __future__ import annotations

import dataclasses
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

if os.name == "nt":  # the harness drives POSIX Codex homes
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

from tests._settle import settle  # noqa: E402
from tests.test_codex_phase3_fixture import STUB, _codex, run_checks  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "codex"))
import phase3_ctx as ctxm  # noqa: E402
import phase3_engine as engine_mod  # noqa: E402
from phase3_runs_hook import BREAKER_INSTRUCTION  # noqa: E402
import phase3_fixture as fixture  # noqa: E402
import phase3_runs as runs  # noqa: E402
import phase3_runs_hook as hook_runs  # noqa: E402
from phase3_model import Status  # noqa: E402
from phase3_requests import ModelCall  # noqa: E402

BOX = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}, "claimant": "i101", "lease_s": 30}

pytestmark = [pytest.mark.slow, pytest.mark.skipif(_codex() is None, reason="needs a codex binary")]


@pytest.fixture(scope="module")
def peek_market(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return fixture.write_peek_marketplace(tmp_path_factory.mktemp("peek-market") / "market", STUB)


def _recording(engines: list[Any]) -> type[engine_mod.StubIdentityEngine]:
    class Recording(engine_mod.StubIdentityEngine):
        def __init__(self, **kw: Any) -> None:
            super().__init__(**kw)
            engines.append(self)

    return Recording


def _act(session: Any, out: Any, tool: str, send: Any = None, *, failed: bool = False, unchecked: bool = False, **arguments: Any) -> Any:
    """Play one model tool call after the prompt: ``send()`` is the engine request the tool sends (None: it sent nothing), and the call is
    recorded with the time span around it, floored at the end of the prompt's hook."""
    began = time.monotonic()
    reply = send() if send else None
    call = ModelCall(tool, began, time.monotonic(), f"call-{tool}-{began:.3f}", floor_s=out.hook_completed_s or 0.0, arguments=arguments,
                     failed=failed, unchecked=unchecked)
    session.tool_calls.append(call)
    return reply, dataclasses.replace(out, tool_calls=out.tool_calls + (call,))


def _claim_loop(session: Any, out: Any, engine: Any) -> Any:
    """The model's claim, ack and empty poll of the mailbox skill: three tool calls, each with its own span."""
    token = engine.issued[0].token
    claim, out = _act(session, out, "tuple_in", lambda: engine.handle("POST", "/v1/tuples/in", token, BOX)[1], claimant="i101")
    _, out = _act(session, out, "tuple_ack", lambda: engine.handle("POST", "/v1/tuples/ack", token,
                                                                    {"claim_id": claim["claim_id"], "claimant": "i101"}), claimant="i101")
    _, out = _act(session, out, "tuple_in", lambda: engine.handle("POST", "/v1/tuples/in", token, BOX)[1], claimant="i101")
    return out


def _bare(text: str) -> str:
    """The prompt text without the breaker scenario's no-tool-call instruction, which the breaker check puts in front of each prompt."""
    return text.removeprefix(BREAKER_INSTRUCTION)


@pytest.mark.parametrize("explained", [True, False])
def test_a_request_after_a_hung_hook_is_the_models_only_when_a_tool_call_explains_it(tmp_path: Path, peek_market: Path,
                                                                                    monkeypatch: pytest.MonkeyPatch, explained: bool) -> None:
    """After the first hung prompt the model claims with ``tuple_in`` into the hung engine. With the tool call recorded around the request
    it is the model's and the breaker part passes; without one nothing explains it, so it is a request that began after the read deadline."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        if _bare(text) == "hung read 1":
            past = self.ctx.clock() + 0.2  # past the hook's window and its 0.05 s edge
            settle(lambda: self.ctx.clock() < past, what="the harness clock past the hook's window")
            send = lambda: engines[-1].handle("POST", "/v1/tuples/in", engines[-1].issued[0].token, BOX)  # noqa: E731
            if explained:
                _, out = _act(self, out, "tuple_in", send, claimant="i101")
            else:
                send()
        return out

    monkeypatch.setattr(hook_runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (hook_runs.check_hook_timeout,))["results"]["hook-timeout:breaker"]
    if explained:
        assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
        assert "POST /v1/tuples/in at +" in result.reason and "through its tool tuple_in" in result.reason
    else:
        assert result.status == Status.FAIL and "began after the 1.5 s read deadline" in result.reason, result.reason
        assert "POST /v1/tuples/in at +" in result.reason and "no model tool call explains it" in result.reason


@pytest.mark.parametrize("repeat", [False, True])
def test_two_tuple_rd_calls_codex_marked_failed_against_the_hung_engine_explain_their_rd_requests(tmp_path: Path, peek_market: Path,
                                                                                                    monkeypatch: pytest.MonkeyPatch,
                                                                                                    repeat: bool) -> None:
    """The real-model run's shape (r4 F1): after the first hung prompt the model reads its mailbox with ``tuple_rd`` twice; the engine
    hangs, Codex marks both calls Failed, and each call's request (with the client's one identical retry, when ``repeat``) is in its span.
    The breaker part blames no request the hook did not send."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt
    rd = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}}

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        if _bare(text) == "hung read 1":
            past = self.ctx.clock() + 0.2  # past the hook's window and its 0.05 s edge
            settle(lambda: self.ctx.clock() < past, what="the harness clock past the hook's window")
            engine = engines[-1]

            def send() -> None:
                for _ in range(2 if repeat else 1):
                    engine.handle("POST", "/v1/tuples/rd", engine.issued[0].token, rd)

            for _ in range(2):
                _, out = _act(self, out, "tuple_rd", send, failed=True, **rd)
        return out

    monkeypatch.setattr(hook_runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (hook_runs.check_hook_timeout,))["results"]["hook-timeout:breaker"]
    assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
    assert "POST /v1/tuples/rd at +" in result.reason and "through its tool tuple_rd" in result.reason


@pytest.mark.parametrize("other", ["tuple_in", "peek_while_the_breaker_is_open", "peek_at_another_time"])
def test_a_request_the_hook_makes_after_its_deadline_still_fails_beside_the_models_other_calls(tmp_path: Path, peek_market: Path,
                                                                                               monkeypatch: pytest.MonkeyPatch,
                                                                                               other: str) -> None:
    """The straggler fixture retries a mailbox read after the deadline. A ``tuple_in`` call explains no mailbox read, and neither does a
    model ``mailbox_peek`` that sent nothing (the server skips the read while its breaker is open) or ran at another time (defect SB3)."""
    engines: list[Any] = []
    injected: list[str] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        if other == "tuple_in":
            _, out = _act(self, out, "tuple_in", lambda: engines[-1].handle("POST", "/v1/tuples/in", engines[-1].issued[0].token, BOX),
                          claimant="i101")
        elif other == "peek_while_the_breaker_is_open" and _bare(text) == "hung read 1":
            injected.append(other)
            _, out = _act(self, out, "mailbox_peek", unchecked=True)  # the skipped read: the fixed notice, no request went out
        elif other == "peek_at_another_time" and _bare(text) == "hung read 1":
            injected.append(other)
            _, out = _act(self, out, "mailbox_peek")  # a peek whose span ends before the straggler read of this hung prompt begins
        return out

    monkeypatch.setattr(hook_runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (hook_runs.check_hook_timeout,), STUB_STRAGGLER="1")["results"]["hook-timeout:breaker"]
    assert other == "tuple_in" or injected, f"the {other} call never ran, so the case proves nothing"
    assert result.status == Status.FAIL and "began after the 1.5 s read deadline" in result.reason, result.reason
    assert "POST /v1/tuples/mailbox_peek at +" in result.reason and "no model tool call explains it" in result.reason


def test_mail_the_model_claims_after_the_outage_is_no_failure_for_the_unavailable_turn(tmp_path: Path, peek_market: Path,
                                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """After the healthy prompt the model claims and acks each message the hook showed: the hook's reads took nothing."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        if _bare(text) == "healthy prompt after the outage":
            out = _claim_loop(self, _claim_loop(self, out, engines[-1]), engines[-1])
        return out

    monkeypatch.setattr(runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (runs.check_nexus_unavailable,))["results"]["nexus-unavailable:turn"]
    assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
    assert "the model then took 2 of them itself" in result.reason and "through its tool tuple_in" in result.reason


def test_a_hook_that_delivers_nothing_after_the_outage_fails_even_when_the_model_claims_the_mail(tmp_path: Path, peek_market: Path,
                                                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect SB2: the hook's context after the outage shows neither message, and the model then claims both. The model's claim comes
    after the hook, so it says nothing about what the hook delivered; the part fails and does not say the hook delivered."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        if _bare(text) == "healthy prompt after the outage":
            out = dataclasses.replace(_claim_loop(self, _claim_loop(self, out, engines[-1]), engines[-1]), model_input="nothing from the hook")
        return out

    monkeypatch.setattr(runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (runs.check_nexus_unavailable,))["results"]["nexus-unavailable:turn"]
    assert result.status == Status.FAIL and "did not deliver" in result.reason, f"{result.status.value}: {result.reason}"
    assert "delivered both" not in result.reason


def test_a_claim_the_hook_made_is_not_excused_by_the_models_own_claim_loop_after_it(tmp_path: Path, peek_market: Path,
                                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect SB1: a hook whose read claims what it shows (``STUB_PEEK_CLAIMS``), then a model that claims, acks and polls an empty box
    with its own ``tuple_in`` and ``tuple_ack``. The hook's claim came before every call of the model, so no call explains it."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        return _claim_loop(self, out, engines[-1]) if _bare(text) == "check mail after the reload" else out

    monkeypatch.setattr(runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (runs.check_mcp_reload,), STUB_PEEK_CLAIMS="1")["results"]["mcp-reload:turn"]
    assert result.status == Status.FAIL and "no model tool call explains" in result.reason, f"{result.status.value}: {result.reason}"


def test_the_breaker_part_still_judges_the_breaker_when_the_model_took_the_mail_in_an_earlier_prompt(tmp_path: Path, peek_market: Path,
                                                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """The model, told the mail could not be checked, claims and acks the pending message in a skipped prompt. The part passes on the
    breaker's own evidence: a message sent just before the healthy prompt is the one the hook delivers."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        return _claim_loop(self, out, engines[-1]) if _bare(text) == "inside the window, engine back" else out

    monkeypatch.setattr(hook_runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (hook_runs.check_hook_timeout,))["results"]["hook-timeout:breaker"]
    assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
    assert "the model took 1 message(s) itself" in result.reason and "a message sent just before the healthy prompt was delivered" in result.reason
