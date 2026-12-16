# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.3.5; scripts/codex/phase3_requests.py; scripts/codex/phase3_runs_hook.py; scripts/codex/phase3_runs.py
# class: U
"""The turn parts that a real model's own tool calls must not fail, run against the fixture server (RDR-268 Steps 14 and 17).

The fixture model offers Codex no tools, so each test plays the model: after the prompt it sends the engine request a tool call would
and records the tool call Codex would report (``TurnSession.tool_calls`` and the prompt's own).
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

from tests.test_codex_phase3_fixture import STUB, _codex, run_checks  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "codex"))
import phase3_ctx as ctxm  # noqa: E402
import phase3_engine as engine_mod  # noqa: E402
import phase3_fixture as fixture  # noqa: E402
import phase3_runs as runs  # noqa: E402
import phase3_runs_hook as hook_runs  # noqa: E402
from phase3_model import Status  # noqa: E402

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


@pytest.mark.parametrize("explained", [True, False])
def test_a_request_after_a_hung_hook_is_the_models_only_when_a_tool_call_explains_it(tmp_path: Path, peek_market: Path,
                                                                                    monkeypatch: pytest.MonkeyPatch, explained: bool) -> None:
    """After the first hung prompt the model claims with ``tuple_in`` into the hung engine. With the tool call recorded it is the model's
    and the breaker part passes; without one nothing explains it, so it is a request that began after the read deadline."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        if text == "hung read 1":
            time.sleep(0.2)  # past the hook's window and its 0.05 s edge
            engines[-1].handle("POST", "/v1/tuples/in", engines[-1].issued[0].token, BOX)
            calls = ("tuple_in",) if explained else ()
            self.tool_calls.extend(calls)
            out = dataclasses.replace(out, tool_calls=calls)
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


def test_a_request_the_hook_makes_after_its_deadline_still_fails_when_the_model_called_other_tools(tmp_path: Path, peek_market: Path,
                                                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """The straggler fixture retries a mailbox read after the deadline. A model that called ``tuple_in`` in the same prompt explains
    no mailbox read, so the part still fails and names the read by route."""
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        self.tool_calls.append("tuple_in")
        return dataclasses.replace(out, tool_calls=out.tool_calls + ("tuple_in",))

    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (hook_runs.check_hook_timeout,), STUB_STRAGGLER="1")["results"]["hook-timeout:breaker"]
    assert result.status == Status.FAIL and "began after the 1.5 s read deadline" in result.reason, result.reason
    assert "POST /v1/tuples/mailbox_peek at +" in result.reason and "no model tool call explains it" in result.reason


def test_mail_the_model_claims_after_the_outage_is_no_failure_for_the_unavailable_turn(tmp_path: Path, peek_market: Path,
                                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """After the healthy prompt the model claims and acks each message the hook showed: the hook's reads took nothing."""
    engines: list[Any] = []
    real_prompt = ctxm.TurnSession.prompt

    def prompt(self: Any, text: str, **kw: Any) -> Any:
        out = real_prompt(self, text, **kw)
        if text == "healthy prompt after the outage":
            engine = engines[-1]
            for _ in range(2):
                claim = engine.handle("POST", "/v1/tuples/in", engine.issued[0].token, BOX)[1]
                engine.handle("POST", "/v1/tuples/ack", engine.issued[0].token, {"claim_id": claim["claim_id"], "claimant": "i101"})
                self.tool_calls.extend(["tuple_in", "tuple_ack"])
        return out

    monkeypatch.setattr(runs, "StubIdentityEngine", _recording(engines))
    monkeypatch.setattr(ctxm.TurnSession, "prompt", prompt)
    result = run_checks(tmp_path, peek_market, (runs.check_nexus_unavailable,))["results"]["nexus-unavailable:turn"]
    assert result.status == Status.PASS, f"{result.status.value}: {result.reason}"
    assert "the model then took 2 of them itself" in result.reason and "through its tool tuple_in" in result.reason
