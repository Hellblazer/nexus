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

import itertools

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
from phase3_requests import ModelCall  # noqa: E402


_MINTS = itertools.count(1)


def _mint_body() -> dict[str, Any]:
    """Process evidence for one mint: a fresh session on a fresh pid, as the product's own mint carries (missing_evidence otherwise)."""
    n = next(_MINTS)
    return {"session_id": f"s-mint-{n}", "host": "host-a", "pid": 1000 + n, "started_at": 1000 + n,
            "proc_start": "2026-12-18T10:00:00Z"}

BOX = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}, "claimant": "i101", "lease_s": 30}


def _req(path: str, at_s: float = 2.1, method: str = "POST", body: Any = None) -> lapse.EngineRequest:
    return lapse.EngineRequest(at_s, method, path, body=body)


def _call(tool: str, start: float = 2.0, end: float = 3.0, floor: float = 0.0, *, failed: bool = False, unchecked: bool = False,
          **arguments: Any) -> ModelCall:
    return ModelCall(tool, start, end, f"{tool}@{start}", floor, arguments, failed=failed, unchecked=unchecked)


class TestSplitAfterTheHook:
    def test_a_claim_request_inside_the_span_of_the_models_tuple_in_is_the_models(self) -> None:
        split = reqs.split_after_hook([_req("/v1/tuples/in")], [_call("tuple_in")])
        assert not split.hook and [(r.path, tool) for r, tool in split.model] == [("/v1/tuples/in", "tuple_in")]

    def test_the_same_request_with_no_tool_call_is_left_to_the_hook(self) -> None:
        split = reqs.split_after_hook([_req("/v1/tuples/in")], [])
        assert [r.path for r in split.hook] == ["/v1/tuples/in"] and not split.model

    @pytest.mark.parametrize("span", [(5.0, 6.0), (0.5, 1.5)])
    def test_a_call_that_ran_at_another_time_explains_nothing(self, span: tuple[float, float]) -> None:
        assert reqs.split_after_hook([_req("/v1/tuples/in", 2.1)], [_call("tuple_in", *span)]).hook

    def test_a_call_explains_nothing_at_or_before_the_hooks_end(self) -> None:
        assert reqs.split_after_hook([_req("/v1/tuples/in", 2.1)], [_call("tuple_in", 2.0, 3.0, floor=2.1)]).hook  # at the hook's end
        assert reqs.split_after_hook([_req("/v1/tuples/in", 2.1)], [_call("tuple_in", 2.0, 3.0, floor=2.5)]).hook  # before it
        assert not reqs.split_after_hook([_req("/v1/tuples/in", 2.1)], [_call("tuple_in", 2.0, 3.0, floor=2.05)]).hook

    def test_a_mailbox_read_is_the_models_only_inside_the_span_of_its_mailbox_peek(self) -> None:
        peek = [_req("/v1/tuples/mailbox_peek")]
        assert [r.path for r in reqs.split_after_hook(peek, [_call("tuple_in"), _call("tuple_ack")]).hook] == ["/v1/tuples/mailbox_peek"]
        assert not reqs.split_after_hook(peek, [_call("mailbox_peek")]).hook

    def test_the_span_slack_is_a_quarter_second_before_the_started_notice_and_nothing_after_the_completion(self) -> None:
        call = _call("tuple_in", 2.0, 3.0)
        assert not reqs.split_after_hook([_req("/v1/tuples/in", 1.8)], [call]).hook  # started - 0.2
        assert reqs.split_after_hook([_req("/v1/tuples/in", 1.7)], [call]).hook  # started - 0.3
        assert reqs.split_after_hook([_req("/v1/tuples/in", 3.01)], [call]).hook

    def test_a_late_hook_read_is_not_excused_by_a_peek_call_that_ran_at_another_time(self) -> None:
        """Defect SB3: the hook's straggler read at 7 s and a model ``mailbox_peek`` that ran at 20 s (it may never have reached the
        engine). Counting calls excused the read; time does not."""
        split = reqs.split_after_hook([_req("/v1/tuples/mailbox_peek", 7.0)], [_call("mailbox_peek", 20.0, 21.0)])
        assert [r.at_s for r in split.hook] == [7.0]

    def test_a_peek_that_sent_nothing_explains_nothing_beside_it(self) -> None:
        """A model peek during an open breaker sends no request (the server skips the read); the straggler read next to it stays the hook's."""
        split = reqs.split_after_hook([_req("/v1/tuples/mailbox_peek", 7.0)], [_call("mailbox_peek", 3.0, 3.1)])
        assert [r.at_s for r in split.hook] == [7.0]

    def test_one_mailbox_peek_call_explains_one_read_and_the_second_is_the_hooks(self) -> None:
        peeks = [_req("/v1/tuples/mailbox_peek", 2.1), _req("/v1/tuples/mailbox_peek", 2.4)]
        split = reqs.split_after_hook(peeks, [_call("mailbox_peek")])
        assert len(split.model) == 1 and [r.at_s for r in split.hook] == [2.4]

    @pytest.mark.parametrize("path", ["/version", "/v1/identity", "/v1/identity/i101/bind"])
    def test_the_probe_and_the_bind_of_a_models_peek_are_the_models_and_a_second_of_each_is_not(self, path: str) -> None:
        twice = [_req(path, 2.1), _req(path, 2.2)]
        split = reqs.split_after_hook(twice, [_call("mailbox_peek")])
        assert len(split.model) == 1 and len(split.hook) == 1
        other_tool = reqs.split_after_hook(twice, [_call("tuple_in")]).hook  # any call binds once, only a peek probes or reads
        assert len(other_tool) == (1 if path != "/version" else 2)

    def test_sender_lookups_follow_the_peeks_read_and_are_bounded(self) -> None:
        read = _req("/v1/tuples/mailbox_peek", 2.1)
        lookups = [_req(f"/v1/identity/sessions/s{n}", 2.2 + n / 100, "GET") for n in range(reqs.LOOKUPS_PER_PEEK + 1)]
        split = reqs.split_after_hook([read, *lookups], [_call("mailbox_peek")])
        assert len(split.model) == 1 + reqs.LOOKUPS_PER_PEEK and [r.path for r in split.hook] == [lookups[-1].path]
        assert len(reqs.split_after_hook(lookups[:5], [_call("mailbox_peek")]).hook) == 5  # no read in the span: no lookup is its

    def test_a_request_off_the_hooks_path_is_the_models_only_when_the_tool_that_sends_it_ran_then(self) -> None:
        scratch = [_req("/v1/t1/list")]
        assert not reqs.split_after_hook(scratch, [_call("scratch")]).hook
        for wrong in ("tuple_in", "memory_search", "mailbox_peek"):
            assert [r.path for r in reqs.split_after_hook(scratch, [_call(wrong)]).hook] == ["/v1/t1/list"], wrong
        assert [r.path for r in reqs.split_after_hook(scratch, []).hook] == ["/v1/t1/list"]

    def test_an_off_route_claim_after_only_memory_search_is_the_hooks(self) -> None:
        for calls in ([_call("memory_search")], [_call("tuple_ack")], [_call("tuple_in", 8.0, 9.0)]):
            assert [r.path for r in reqs.split_after_hook([_req("/v1/tuples/in")], calls).hook] == ["/v1/tuples/in"]

    def test_a_call_whose_arguments_contradict_the_request_does_not_explain_it(self) -> None:
        claim = _req("/v1/tuples/in", body={"subspace": "mailbox/i101", "claimant": "i101"})
        assert reqs.split_after_hook([claim], [_call("tuple_in", claimant="i999")]).hook
        assert not reqs.split_after_hook([claim], [_call("tuple_in", claimant="i101")]).hook

    def test_describe_names_each_request_by_route_and_time_and_who_made_it(self) -> None:
        split = reqs.split_after_hook([_req("/v1/tuples/in", 12.5), _req("/v1/tuples/mailbox_peek", 13.0, "GET")],
                                      [_call("tuple_in", 12.0, 13.5)])
        text = split.describe(origin_s=10.0)
        assert "POST /v1/tuples/in at +2.5 s (the model, through its tool tuple_in)" in text
        assert "GET /v1/tuples/mailbox_peek at +3.0 s (no model tool call explains it)" in text
        assert reqs.split_after_hook([], []).describe() == "no request"


class TestACallCodexMarkedFailedAndTheClientsRetry:
    """Defect F1 (r4): a real model's ``tuple_rd`` against a hung engine fails (Codex marks the call Failed), and the tool client sends
    its request again once. The requests are the call's, in its span; they are not the hook's."""

    def test_the_runs_exact_shape_two_failed_tuple_rd_calls_explain_their_rd_requests(self) -> None:
        rd = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}}
        requests = [_req("/v1/tuples/rd", 5.0, body=rd), _req("/v1/tuples/rd", 35.0, body=rd)]
        calls = [_call("tuple_rd", 4.9, 34.0, failed=True), _call("tuple_rd", 34.9, 65.0, failed=True)]
        split = reqs.split_after_hook(requests, calls)
        assert not split.hook and [tool for _, tool in split.model] == ["tuple_rd", "tuple_rd"]

    def test_one_call_explains_its_request_and_the_clients_one_identical_retry_and_no_third(self) -> None:
        body = {"subspace": "mailbox/i101", "claimant": "i101"}
        three = [_req("/v1/tuples/in", 2.1, body=body), _req("/v1/tuples/in", 2.4, body=body), _req("/v1/tuples/in", 2.6, body=body)]
        split = reqs.split_after_hook(three, [_call("tuple_in")])
        assert len(split.model) == 2 and [r.at_s for r in split.hook] == [2.6]

    def test_two_overlapping_calls_each_explain_their_request_and_its_retry(self) -> None:
        body = {"claimant": "i101"}
        four = [_req("/v1/tuples/in", at, body=body) for at in (2.12, 2.18, 2.35, 2.4)]
        split = reqs.split_after_hook(four, [_call("tuple_in", 2.0, 2.3), _call("tuple_in", 2.1, 2.5)])
        assert not split.hook and len(split.model) == 4

    def test_a_second_request_that_is_not_the_same_route_and_arguments_is_no_retry(self) -> None:
        a = _req("/v1/tuples/in", 2.1, body={"claimant": "i101"})
        for other in (_req("/v1/tuples/in", 2.4, body={"claimant": "i101", "n": 2}), _req("/v1/tuples/inp", 2.4, body={"claimant": "i101"})):
            assert [r.at_s for r in reqs.split_after_hook([a, other], [_call("tuple_in")]).hook] == [2.4]

    def test_a_retry_is_the_calls_only_when_the_call_would_explain_it_by_time_and_arguments(self) -> None:
        body = {"claimant": "i101"}
        late = [_req("/v1/tuples/in", 2.1, body=body), _req("/v1/tuples/in", 9.0, body=body)]
        assert [r.at_s for r in reqs.split_after_hook(late, [_call("tuple_in")]).hook] == [9.0]

    def test_a_failed_call_explains_no_request_outside_its_span_or_of_another_verb(self) -> None:
        assert reqs.split_after_hook([_req("/v1/tuples/rd", 20.0)], [_call("tuple_rd", 4.9, 6.0, failed=True)]).hook
        assert reqs.split_after_hook([_req("/v1/tuples/in", 5.0)], [_call("tuple_rd", 4.9, 6.0, failed=True)]).hook

    def test_a_failed_call_may_not_explain_mail_it_took(self) -> None:
        engine = engine_mod.StubIdentityEngine(life_s=3600, clock=lambda: 100.0)
        owner = engine.handle("POST", "/v1/identity", None, _mint_body())[1]
        msg = engine.deliver("i101", "i900", "to the codex thread")
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)  # a claim that took mail, inside a call Codex marked Failed
        failed = ctxm.who_handled(engine, [_call("tuple_in", 99.9, 100.1, failed=True)])
        assert not failed.ok and [m for m, _ in failed.unexplained] == [msg]
        assert ctxm.who_handled(engine, [_call("tuple_in", 99.9, 100.1)]).ok  # the same call, completed
        assert ctxm.mail_taken(engine, "i101", [msg], [_call("tuple_in", 99.9, 100.1, failed=True)]).why


class TestAPeekTheBreakerSkipped:
    """Defect F2 (r4): a model ``mailbox_peek`` that returned the fixed notice in a few milliseconds sent no read. A hook straggler read
    that lands in its span (and slack) stays the hook's; a peek that waited on the engine for the deadline earns the read."""

    def test_a_skipped_peek_overlapping_a_hook_straggler_read_leaves_the_read_with_the_hook(self) -> None:
        read = _req("/v1/tuples/mailbox_peek", 3.005)
        skipped = _call("mailbox_peek", 3.0, 3.01, unchecked=True)
        assert [r.at_s for r in reqs.split_after_hook([read], [skipped]).hook] == [3.005]
        assert not reqs.split_after_hook([read], [_call("mailbox_peek", 3.0, 3.01)]).hook  # a peek that answered with mail is the model's

    def test_an_unchecked_peek_that_waited_on_the_engine_for_the_deadline_earns_its_read_and_probe(self) -> None:
        waited = _call("mailbox_peek", 3.0, 3.0 + reqs.READ_DEADLINE_S, unchecked=True)
        split = reqs.split_after_hook([_req("/version", 3.05), _req("/v1/tuples/mailbox_peek", 3.1)], [waited])
        assert not split.hook and len(split.model) == 2

    def test_a_skipped_peek_still_earns_the_bind_it_started(self) -> None:
        assert not reqs.split_after_hook([_req("/v1/identity/i101/bind", 3.005)], [_call("mailbox_peek", 3.0, 3.01, unchecked=True)]).hook

    def test_a_skipped_peek_earns_no_probe_and_no_lookup(self) -> None:
        skipped = _call("mailbox_peek", 3.0, 3.01, unchecked=True)
        for path in ("/version", "/v1/identity/sessions/s1"):
            assert [r.path for r in reqs.split_after_hook([_req(path, 3.005)], [skipped]).hook] == [path]


class TestTheBindOfAnyNexusToolCall:
    """Defect F3 (r4). ``thread_identity._bound_call`` binds the thread's identity before ANY ``tools/call`` of a thread without a
    lease (``ensure_for_call``); the capability probe (``mail_peek._peek``) and the sender lookups (``mail_peek.render``) are the peek's
    alone. So a bind in the span of a ``tuple_in`` is the model's (once), a probe or a lookup there is not."""

    @pytest.mark.parametrize("tool", ["tuple_in", "tuple_rd", "scratch", "memory_search"])
    def test_one_bind_inside_any_nexus_tool_call_is_the_models(self, tool: str) -> None:
        twice = [_req("/v1/identity/i101/bind", 2.1), _req("/v1/identity", 2.2)]
        split = reqs.split_after_hook(twice[:1], [_call(tool)])
        assert not split.hook and [t for _, t in split.model] == [tool]
        assert len(reqs.split_after_hook(twice, [_call(tool)]).hook) == 1  # a second bind in one call is not

    @pytest.mark.parametrize("path", ["/version", "/v1/identity/sessions/s1"])
    def test_a_probe_or_a_lookup_inside_a_non_peek_call_is_the_hooks(self, path: str) -> None:
        assert [r.path for r in reqs.split_after_hook([_req(path)], [_call("tuple_in")]).hook] == [path]

    def test_a_bind_outside_every_span_or_at_the_hooks_end_is_the_hooks(self) -> None:
        assert reqs.split_after_hook([_req("/v1/identity", 9.0)], [_call("tuple_in")]).hook
        assert reqs.split_after_hook([_req("/v1/identity", 2.1)], [_call("tuple_in", 2.0, 3.0, floor=2.1)]).hook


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
        split = hook_runs.stray_split(engine, 2.0, 10.0, [_call("tuple_in", 4.9, 5.2)])
        assert [r.path for r in split.hook] == ["/v1/tuples/mailbox_peek"] and [t for _, t in split.model] == ["tuple_in"]
        assert hook_runs.stray_after(engine, 2.0, 10.0, [_call("tuple_in", 4.9, 5.2)]) == 1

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
        owner = engine.handle("POST", "/v1/identity", None, _mint_body())[1]
        return engine, owner, engine.deliver("i101", "i900", "to the codex thread")

    def test_nothing_taken_is_no_finding(self) -> None:
        engine, _, msg = self._setup()
        taken = ctxm.mail_taken(engine, "i101", [msg], [])
        assert taken.why is None and not taken.by_model

    def test_a_message_the_models_own_claim_and_ack_took_is_no_finding_and_is_reported_as_taken(self) -> None:
        engine, owner, msg = self._setup()
        claim = engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)[1]
        engine.handle("POST", "/v1/tuples/ack", owner["identity_token"], {"claim_id": claim["claim_id"], "claimant": "i101"})
        taken = ctxm.mail_taken(engine, "i101", [msg], [_call("tuple_in", 99.9, 100.1), _call("tuple_ack", 99.9, 100.1)])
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
        assert ctxm.mail_taken(engine, "i101", [msg], [_call("tuple_ack", 99.9, 100.1)]).why

    def test_a_message_gone_from_the_list_with_no_request_behind_it_fails(self) -> None:
        engine, _, msg = self._setup()
        engine.mail[0].state = "acked"  # what the engine would not do without a request
        taken = ctxm.mail_taken(engine, "i101", [msg], [])
        assert taken.why and msg[:12] in taken.why

    def test_a_claim_the_hook_made_before_the_models_own_calls_is_not_excused_by_them(self) -> None:
        """Defect SB1 through ``mail_taken``: the hook's claim at 100, then a model claim loop that began at 104."""
        engine, owner, msg = self._setup()
        engine.handle("POST", "/v1/tuples/in", owner["identity_token"], BOX)
        calls = [_call("tuple_in", 104.0, 104.5), _call("tuple_ack", 105.0, 105.5), _call("tuple_in", 106.0, 106.5)]
        taken = ctxm.mail_taken(engine, "i101", [msg], calls)
        assert taken.why and "no model tool call explains" in taken.why
