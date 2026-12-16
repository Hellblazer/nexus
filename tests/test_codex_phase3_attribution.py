# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.3.5; scripts/codex/phase3_requests.py; scripts/codex/phase3_ctx.py; scripts/codex/phase3_runs_hook.py
# class: U
"""Whose engine request is it: the hook's read or the model's own tool call (RDR-268 Steps 14 and 17, nexus-c6t9v.3.5).

A real model, told "Nexus: mail could not be checked", acts after the hook: it calls tools, and the tools reach the same engine. The
checks that count the hook's requests (nothing after the read deadline) or the mail it took (a peek takes nothing) must not blame the
hook for those, and must still blame it for a request nothing the model did can explain.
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
import phase3_lapse as lapse  # noqa: E402
import phase3_requests as reqs  # noqa: E402
import phase3_runs_hook as hook_runs  # noqa: E402

BOX = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}, "claimant": "i101", "lease_s": 30}


def _req(path: str, at_s: float = 2.1, method: str = "POST") -> lapse.EngineRequest:
    return lapse.EngineRequest(at_s, method, path)


class TestSplitAfterTheHook:
    def test_a_claim_request_that_the_models_tuple_in_explains_is_the_models(self) -> None:
        split = reqs.split_after_hook([_req("/v1/tuples/in")], ["tuple_in"])
        assert not split.hook and [(r.path, tool) for r, tool in split.model] == [("/v1/tuples/in", "tuple_in")]

    def test_the_same_request_with_no_tool_call_is_left_to_the_hook(self) -> None:
        split = reqs.split_after_hook([_req("/v1/tuples/in")], [])
        assert [r.path for r in split.hook] == ["/v1/tuples/in"] and not split.model

    def test_a_mailbox_read_is_the_models_only_when_it_called_mailbox_peek(self) -> None:
        peek = [_req("/v1/tuples/mailbox_peek")]
        assert [r.path for r in reqs.split_after_hook(peek, ["tuple_in", "tuple_ack"]).hook] == ["/v1/tuples/mailbox_peek"]
        assert not reqs.split_after_hook(peek, ["mailbox_peek"]).hook

    def test_one_mailbox_peek_call_explains_one_read_and_the_second_is_the_hooks(self) -> None:
        peeks = [_req("/v1/tuples/mailbox_peek", 2.1), _req("/v1/tuples/mailbox_peek", 2.4)]
        split = reqs.split_after_hook(peeks, ["mailbox_peek"])
        assert len(split.model) == 1 and [r.at_s for r in split.hook] == [2.4]

    @pytest.mark.parametrize("path", ["/version", "/v1/identity", "/v1/identity/i101/bind"])
    def test_the_probe_and_the_bind_of_a_models_peek_are_the_models_and_a_second_of_each_is_not(self, path: str) -> None:
        twice = [_req(path, 2.1), _req(path, 2.2)]
        split = reqs.split_after_hook(twice, ["mailbox_peek"])
        assert len(split.model) == 1 and len(split.hook) == 1
        assert len(reqs.split_after_hook(twice, ["tuple_in"]).hook) == 2

    def test_a_request_off_the_hooks_path_is_the_models_after_any_other_tool_and_not_after_a_peek(self) -> None:
        scratch = [_req("/v1/t1/list")]
        assert not reqs.split_after_hook(scratch, ["tuple_in"]).hook
        assert not reqs.split_after_hook(scratch, ["memory_search"]).hook
        assert [r.path for r in reqs.split_after_hook(scratch, ["mailbox_peek"]).hook] == ["/v1/t1/list"]
        assert [r.path for r in reqs.split_after_hook(scratch, []).hook] == ["/v1/t1/list"]

    def test_describe_names_each_request_by_route_and_time_and_who_made_it(self) -> None:
        split = reqs.split_after_hook([_req("/v1/tuples/in", 12.5), _req("/v1/tuples/mailbox_peek", 13.0, "GET")], ["tuple_in"])
        text = split.describe(origin_s=10.0)
        assert "POST /v1/tuples/in at +2.5 s (the model, through its tool tuple_in)" in text
        assert "GET /v1/tuples/mailbox_peek at +3.0 s (no model tool call explains it)" in text
        assert reqs.split_after_hook([], []).describe() == "no request"


class TestStrayAfterAHungPrompt:
    def _engine(self) -> tuple[engine_mod.StubIdentityEngine, list[float]]:
        now = [5.0]
        engine = engine_mod.StubIdentityEngine(life_s=3600, clock=lambda: now[0])
        engine.mode = "hang"
        return engine, now

    def test_a_request_after_the_hook_that_a_tool_call_explains_is_not_a_stray_and_one_nothing_explains_is(self) -> None:
        engine, now = self._engine()
        engine.handle("POST", "/v1/tuples/in", "t", BOX)
        now[0] = 6.0
        engine.handle("POST", "/v1/tuples/mailbox_peek", "t", {})
        assert hook_runs.stray_after(engine, 2.0, 10.0) == 2  # no tool call: both are the hook's
        split = hook_runs.stray_split(engine, 2.0, 10.0, ["tuple_in"])
        assert [r.path for r in split.hook] == ["/v1/tuples/mailbox_peek"] and [t for _, t in split.model] == ["tuple_in"]
        assert hook_runs.stray_after(engine, 2.0, 10.0, ["tuple_in"]) == 1

    def test_renewals_are_never_counted(self) -> None:
        engine, _ = self._engine()
        engine.handle("POST", "/v1/identity/i101/renew", "t", {})
        assert hook_runs.stray_after(engine, 2.0, 10.0) == 0 and not hook_runs.stray_split(engine, 2.0, 10.0, []).model


class TestTheBreakerNamesWhatBeganLate:
    def test_a_late_attempt_in_the_trace_is_reported_with_its_route_and_time(self) -> None:
        from phase3_model import PromptObservation, verify_breaker_trace  # noqa: PLC0415
        bad = PromptObservation(at_s=12.5, latency_s=1.5, hook_status="completed", engine="hang", attempts=1, late_attempts=1,
                                late_what="POST /v1/tuples/mailbox_peek at +2.3 s (no model tool call explains it)", notice=True)
        ok, why = verify_breaker_trace([PromptObservation(at_s=0, latency_s=0.03, hook_status="completed", engine="ok", attempts=1), bad])
        assert not ok and "began after the 1.5 s read deadline" in why and "POST /v1/tuples/mailbox_peek at +2.3 s" in why


class TestMailTakenByTheHookOrByTheModel:
    def _setup(self) -> tuple[engine_mod.StubIdentityEngine, dict[str, Any], str]:
        now = [100.0]
        engine = engine_mod.StubIdentityEngine(life_s=3600, clock=lambda: now[0])
        owner = engine.handle("POST", "/v1/identity", None, {})[1]
        return engine, owner, engine.deliver("i101", "i900", "to the codex thread")

    def test_nothing_taken_is_no_finding(self) -> None:
        engine, _, msg = self._setup()
        taken = ctxm.mail_taken(engine, "i101", [msg], [])
        assert taken.why is None and not taken.by_model

    def test_a_message_the_models_own_claim_and_ack_took_is_no_finding_and_is_reported_as_taken(self) -> None:
        engine, owner, msg = self._setup()
        claim = engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)[1]
        engine.handle("POST", "/v1/tuples/ack", owner["identity_token"], {"claim_id": claim["claim_id"], "claimant": "i101"})
        taken = ctxm.mail_taken(engine, "i101", [msg], ["tuple_in", "tuple_ack"])
        assert taken.why is None and taken.by_model == {msg}

    def test_a_message_taken_by_a_request_no_tool_call_explains_is_the_hooks_and_fails(self) -> None:
        engine, owner, msg = self._setup()
        claim = engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)[1]
        engine.handle("POST", "/v1/tuples/ack", owner["identity_token"], {"claim_id": claim["claim_id"], "claimant": "i101"})
        taken = ctxm.mail_taken(engine, "i101", [msg], [])
        assert taken.why and "no model tool call explains" in taken.why and "/v1/tuples/in" in taken.why

    def test_a_claim_with_only_the_ack_explained_leaves_the_claim_to_the_hook(self) -> None:
        engine, owner, msg = self._setup()
        claim = engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)[1]
        engine.handle("POST", "/v1/tuples/ack", owner["identity_token"], {"claim_id": claim["claim_id"], "claimant": "i101"})
        assert ctxm.mail_taken(engine, "i101", [msg], ["tuple_ack"]).why

    def test_a_message_gone_from_the_list_with_no_request_behind_it_fails(self) -> None:
        engine, _, msg = self._setup()
        engine.mail[0].state = "acked"  # what the engine would not do without a request
        taken = ctxm.mail_taken(engine, "i101", [msg], [])
        assert taken.why and msg[:12] in taken.why
