# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.3.5; scripts/codex/phase3_engine.py; scripts/codex/phase3_stub_server.py
# class: U
"""The Phase 3 stand-in engine answers as the real engine does (RDR-268, nexus-c6t9v.3.5).

Each test pins one rule of the Java engine that the stand-in used to get wrong: the ack answer, which rows a read can see, the
identity fence on the mailbox verbs, the key pattern and the peek body, the session routes, the expired-token rule of
``AuthFilter`` and the fixture server's own calls. Sources: ``TupleHandler``, ``TupleRepository.readCondition``,
``IdentityFence``, ``SessionTokenHandler`` and ``AuthFilter``, all under ``service/src/main/java/dev/nexus/service``.
"""
from __future__ import annotations

import itertools

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from nexus.identity.bind_client import IdentityClient
from nexus.identity.binder import LaunchFacts, SessionBinder
from nexus.identity.holder import normalise_instant, read_registry_entry
from tests.identity.fakes import FakeProcesses

if os.name == "nt":  # the harness drives POSIX Codex homes
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_engine as engine_mod  # noqa: E402
import phase3_mcp as mcp_mod  # noqa: E402


_MINTS = itertools.count(1)


def _mint_body() -> dict[str, Any]:
    """Process evidence for one mint: a fresh session on a fresh pid, as the product's own mint carries (missing_evidence otherwise)."""
    n = next(_MINTS)
    return {"session_id": f"s-mint-{n}", "host": "host-a", "pid": 1000 + n, "started_at": 1000 + n,
            "proc_start": "2026-12-18T10:00:00Z"}

STUB = ROOT / "scripts" / "codex" / "phase3_stub_server.py"
LIFE = 3600.0
THREAD = "019b0000-aaaa-7bbb-8ccc-0000000000bb"
BOX = {"subspace": "mailbox/i101", "keys_pattern": {"to": "i101"}}


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def step(self, seconds: float) -> None:
        self.now += seconds


def _engine(clock: FakeClock | None = None) -> engine_mod.StubIdentityEngine:
    return engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock or FakeClock())


def _mint(engine: engine_mod.StubIdentityEngine) -> dict[str, Any]:
    return engine.handle("POST", "/v1/identity", None, _mint_body())[1]


def _post(engine: engine_mod.StubIdentityEngine, op: str, token: str | None, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return engine.handle("POST", f"/v1/tuples/{op}", token, body)


def _claimed(engine: engine_mod.StubIdentityEngine, owner: dict[str, Any]) -> tuple[str, str]:
    """A message delivered to i101 and claimed by it: ``(message id, claim id)``."""
    msg = engine.deliver("i101", "i900", "hello")
    code, claim = _post(engine, "in", owner["identity_token"], {**BOX, "claimant": "i101", "lease_s": 30})
    assert code == 200 and claim["tuple"]["id"] == msg
    return msg, claim["claim_id"]


def _two() -> tuple[engine_mod.StubIdentityEngine, dict[str, Any], dict[str, Any]]:
    engine = _engine()
    owner, other = _mint(engine), _mint(engine)
    assert (owner["id"], other["id"]) == ("i101", "i102")
    return engine, owner, other


# -- 1. the ack answer and its claimant check (TupleHandler.handleAck, ClaimOwnershipException) ---------------------------


class TestAck:
    def test_an_ack_answers_acked_true_and_a_null_reply_id(self) -> None:
        engine, owner, _ = _two()
        _, claim_id = _claimed(engine, owner)
        assert _post(engine, "ack", owner["identity_token"], {"claim_id": claim_id, "claimant": "i101"}) == (
            200, {"acked": True, "reply_id": None})
        assert engine.mail[0].state == "acked"

    def test_an_ack_by_another_claimant_is_refused_403_claim_ownership_and_the_claim_stays(self) -> None:
        engine, owner, _ = _two()
        _, claim_id = _claimed(engine, owner)
        code, body = _post(engine, "ack", owner["identity_token"], {"claim_id": claim_id, "claimant": "i999"})
        assert code == 403 and body["error"] == "ClaimOwnership"
        assert body["detail"] == f"claim '{claim_id}' is not held by claimant 'i999'"
        assert engine.mail[0].state == "claimed"

    def test_an_ack_of_a_claim_that_is_not_live_is_404_claim_not_found_and_needs_no_token(self) -> None:
        engine, owner, _ = _two()
        _, claim_id = _claimed(engine, owner)
        code, body = _post(engine, "ack", None, {"claim_id": "never-claimed", "claimant": "i101"})
        assert code == 404 and body["error"] == "ClaimNotFound" and "never-claimed" in body["detail"]
        _post(engine, "ack", owner["identity_token"], {"claim_id": claim_id, "claimant": "i101"})
        assert _post(engine, "ack", None, {"claim_id": claim_id, "claimant": "i101"})[1]["error"] == "ClaimNotFound"  # acked: no live claim

    @pytest.mark.parametrize("lease", ["30", "soon", 1.5, True])
    def test_a_renew_whose_lease_is_not_whole_seconds_is_a_400_and_touches_nothing(self, lease: object) -> None:
        engine, owner, _ = _two()
        _, claim_id = _claimed(engine, owner)
        before = len(engine.mail[0].touches)
        code, body = _post(engine, "renew", owner["identity_token"], {"claim_id": claim_id, "claimant": "i101", "lease_s": lease})
        assert code == 400 and "lease_s" in body["error"] and len(engine.mail[0].touches) == before

    def test_a_nack_and_a_release_hand_the_message_back_and_a_renew_answers_a_deadline(self) -> None:
        engine, owner, _ = _two()
        token = owner["identity_token"]
        msg, claim_id = _claimed(engine, owner)
        code, renewed = _post(engine, "renew", token, {"claim_id": claim_id, "claimant": "i101", "lease_s": 30})
        assert code == 200 and set(renewed) == {"lease_until"}
        assert _post(engine, "nack", token, {"claim_id": claim_id, "claimant": "i101"}) == (200, {"nacked": True})
        assert engine.mail[0].state == "pending"
        _, again = _post(engine, "in", token, {**BOX, "claimant": "i101", "lease_s": 30})
        assert again["tuple"]["id"] == msg
        assert _post(engine, "release", token, {"claim_id": again["claim_id"], "claimant": "i101"}) == (200, {"released": True})
        assert engine.mail[0].state == "pending"


# -- 2. a claimed, unacked row is still readable: only an ack consumes (TupleRepository.readCondition) ---------------------


class TestReadsSeeClaimedRows:
    def test_rd_rdp_and_peek_still_show_a_message_a_claim_holds_until_it_is_acked(self) -> None:
        engine, owner, _ = _two()
        msg, claim_id = _claimed(engine, owner)
        for op in ("rd", "rdp"):
            seen = _post(engine, op, None, {**BOX, "n": 5})[1]["tuples"]
            assert [t["id"] for t in seen] == [msg] and seen[0]["claim_state"] == "claimed"
        assert [m["id"] for m in _post(engine, "mailbox_peek", owner["identity_token"], {})[1]["messages"]] == [msg]
        _post(engine, "ack", owner["identity_token"], {"claim_id": claim_id, "claimant": "i101"})
        assert _post(engine, "rd", None, {**BOX, "n": 5})[1] == {"tuples": []}
        assert _post(engine, "mailbox_peek", owner["identity_token"], {})[1] == {"messages": []}

    def test_a_second_claim_by_another_claimant_does_not_take_a_message_that_is_already_claimed(self) -> None:
        engine, owner, _ = _two()
        _claimed(engine, owner)
        for op in ("in", "inp"):
            assert _post(engine, op, owner["identity_token"], {**BOX, "claimant": "i101-other", "lease_s": 30})[1] == {
                "tuple": None, "claim_id": None}
        assert engine.mail[0].claimant == "i101"

    @pytest.mark.parametrize("op", ["in", "inp"])
    def test_the_same_claimant_retaking_gets_its_own_claim_back_not_a_new_one(self, op: str) -> None:
        """``TupleRepository.claimOnce``: a retry after a lost response recovers the SAME tuple and claim id while the lease is live."""
        engine, owner, _ = _two()
        msg, claim_id = _claimed(engine, owner)
        engine.deliver("i101", "i900", "a second message")
        code, again = _post(engine, op, owner["identity_token"], {**BOX, "claimant": "i101", "lease_s": 30})
        assert code == 200 and again["tuple"]["id"] == msg and again["claim_id"] == claim_id
        assert [m.state for m in engine.mail] == ["claimed", "pending"]  # it did not go on to claim the second message
        assert _post(engine, "ack", owner["identity_token"], {"claim_id": claim_id, "claimant": "i101"})[0] == 200
        taken = _post(engine, op, owner["identity_token"], {**BOX, "claimant": "i101", "lease_s": 30})[1]
        assert taken["tuple"]["id"] == engine.mail[1].id and taken["claim_id"] != claim_id  # the acked claim is gone: a fresh take

    def test_the_harness_pending_list_counts_only_messages_nothing_has_touched(self) -> None:
        engine, owner, _ = _two()
        claimed, _claim_id = _claimed(engine, owner)
        assert engine.pending("i101") == []  # a read still shows the claimed one, but the harness's list does not
        untouched = engine.deliver("i101", "i900", "untouched")
        assert [m.id for m in engine.pending("i101")] == [untouched]
        assert [t["id"] for t in _post(engine, "rd", None, {**BOX, "n": 5})[1]["tuples"]] == [claimed, untouched]


# -- 3. the identity fence (IdentityFence.mailboxClaim, mailboxClaimById, requireMailboxReader) ------------------------------


def _claim_body(op: str, claim_id: str) -> dict[str, Any]:
    return {"in": {**BOX, "claimant": "i101", "lease_s": 30}, "inp": {**BOX, "claimant": "i101", "lease_s": 30}}.get(
        op, {"claim_id": claim_id, "claimant": "i101", "lease_s": 30})


class TestFence:
    @pytest.mark.parametrize("op", ["in", "inp"])
    def test_a_tokenless_claim_of_a_mailbox_is_403_identity_token_required(self, op: str) -> None:
        engine, _, _ = _two()
        engine.deliver("i101", "i900", "x")
        code, body = _post(engine, op, None, _claim_body(op, ""))
        assert code == 403 and body["error"] == "identity_token_required" and body["identity"] == "i101"
        assert body["message"] == "a write to the state of i101 needs an identity token"
        assert engine.mail[0].state == "pending"

    @pytest.mark.parametrize("op", ["in", "inp"])
    def test_a_claim_by_another_identity_is_403_not_owner(self, op: str) -> None:
        engine, _, other = _two()
        engine.deliver("i101", "i900", "x")
        code, body = _post(engine, op, other["identity_token"], _claim_body(op, ""))
        assert code == 403 and body["error"] == "not_owner"
        assert (body["identity"], body["token_identity"]) == ("i101", "i102")
        assert body["message"] == "the identity token names i102, not the owner i101"
        assert engine.mail[0].state == "pending"

    @pytest.mark.parametrize("op", ["in", "inp"])
    def test_a_claim_of_a_mailbox_no_identity_owns_is_404_unknown_identity(self, op: str) -> None:
        engine, owner, _ = _two()
        code, body = _post(engine, op, owner["identity_token"],
                           {"subspace": "mailbox/i404", "keys_pattern": {"to": "i404"}, "claimant": "i101", "lease_s": 30})
        assert (code, body["error"], body["identity"]) == (404, "unknown_identity", "i404")
        assert body["message"] == "no identity i404"

    @pytest.mark.parametrize("op", ["ack", "nack", "renew", "release"])
    def test_a_claim_id_verb_without_the_owners_token_is_refused_while_the_claim_is_live(self, op: str) -> None:
        engine, owner, other = _two()
        _, claim_id = _claimed(engine, owner)
        body = _claim_body(op, claim_id)
        assert _post(engine, op, None, body)[1]["error"] == "identity_token_required"
        code, refused = _post(engine, op, other["identity_token"], body)
        assert code == 403 and refused["error"] == "not_owner" and refused["token_identity"] == "i102"
        assert engine.mail[0].state == "claimed"  # neither touched the claim
        assert _post(engine, op, owner["identity_token"], body)[0] == 200

    def test_a_tokenless_peek_is_403_identity_token_required(self) -> None:
        engine, owner, _ = _two()
        engine.deliver("i101", "i900", "x")
        code, body = _post(engine, "mailbox_peek", None, {})
        assert (code, body["error"]) == (403, "identity_token_required")
        assert body["message"] == "reading a mailbox needs the identity token of its owner"
        assert [m["id"] for m in _post(engine, "mailbox_peek", owner["identity_token"], {})[1]["messages"]] == [engine.mail[0].id]

    def test_rd_and_rdp_are_not_fenced_and_a_send_is_open_to_any_caller(self) -> None:
        engine, _, _ = _two()
        sent = _post(engine, "out", None, {"subspace": "mailbox/i101", "keys": {"to": "i101"}, "body": "hi"})
        assert sent[0] == 200
        for op in ("rd", "rdp"):
            assert len(_post(engine, op, None, BOX)[1]["tuples"]) == 1


    def test_a_send_to_an_identity_the_engine_never_minted_is_404_unknown_identity_and_stores_nothing(self) -> None:
        """``IdentityFence.mailboxTarget``: out, out with ``mode=replace`` and an ack reply, judged by absence only."""
        engine, _, _ = _two()
        for extra in ({}, {"mode": "replace"}):
            code, refused = _post(engine, "out", None, {"subspace": "mailbox/i555", "keys": {"to": "i555"}, "body": "hi", **extra})
            assert code == 404 and refused["error"] == "unknown_identity" and refused["identity"] == "i555"
        assert engine.mail == []
        engine.know("i555")  # a record nobody holds still accepts mail: the refusal is by absence only
        assert _post(engine, "out", None, {"subspace": "mailbox/i555", "keys": {"to": "i555"}, "body": "hi"})[0] == 200
        # a name, an agent id and a session id are no identity id: they pass as before
        for address in ("a" + "0" * 16, "some-seat", "00000000-0000-0000-0000-000000000000", "i", "i5x"):
            assert _post(engine, "out", None, {"subspace": f"mailbox/{address}", "keys": {"to": address}, "body": "hi"})[0] == 200

    def test_an_ack_reply_to_an_unknown_identity_is_refused_before_the_ack_and_the_claim_stays_ackable(self) -> None:
        engine, owner, _ = _two()
        msg, claim_id = _claimed(engine, owner)
        reply = {"subspace": "mailbox/i555", "keys": {"to": "i555"}, "body": "answer"}
        code, refused = _post(engine, "ack", owner["identity_token"], {**_claim_body("ack", claim_id), "reply": reply})
        assert code == 404 and refused["error"] == "unknown_identity"
        assert engine.mail[0].id == msg and engine.mail[0].state == "claimed" and len(engine.mail) == 1
        known = {**reply, "subspace": "mailbox/i102", "keys": {"to": "i102"}}
        assert _post(engine, "ack", owner["identity_token"], {**_claim_body("ack", claim_id), "reply": known})[0] == 200


# -- 4. key pattern, the peek body, the read limit and since ------------------------------------------------------------


class TestReadRequests:
    def test_every_key_of_the_pattern_must_match_not_only_to(self) -> None:
        engine, _, _ = _two()
        engine.deliver("i101", "i900", "x")
        assert len(_post(engine, "rd", None, BOX)[1]["tuples"]) == 1
        assert _post(engine, "rd", None, {**BOX, "keys_pattern": {"to": "i101", "topic": "any"}})[1] == {"tuples": []}
        assert _post(engine, "rd", None, {**BOX, "keys_pattern": {"topic": "any"}})[1] == {"tuples": []}
        assert _post(engine, "rd", None, {**BOX, "keys_pattern": {}})[1]["tuples"] != []
        assert _post(engine, "rd", None, {"subspace": "mailbox/i101"})[1]["tuples"] != []

    def test_a_peek_body_may_carry_only_since_and_the_check_comes_before_the_fence(self) -> None:
        engine, owner, _ = _two()
        for token in (owner["identity_token"], None):
            for key in ("subspace", "timeout_s", "n"):
                code, body = _post(engine, "mailbox_peek", token, {key: "x"})
                assert code == 400
                assert body == {"error": f"mailbox_peek reads the caller's own mailbox and takes only 'since', not '{key}'"}
        assert _post(engine, "mailbox_peek", owner["identity_token"], {"since": {}})[0] == 200

    def test_a_descending_read_echoes_the_limit_the_read_really_ran_with(self) -> None:
        engine, _, _ = _two()
        for n in range(3):
            engine.deliver("i101", "i900", f"m{n}")
        for asked, limit in ((5000, 300), (2, 2), (0, 1), (-4, 1)):
            body = _post(engine, "rd", None, {**BOX, "n": asked, "order": "desc"})[1]
            assert (body["order"], body["limit"]) == ("desc", limit) and len(body["tuples"]) == min(limit, 3)
        assert set(_post(engine, "rd", None, {**BOX, "n": 5000})[1]) == {"tuples"}  # ascending: no echo
        assert len(_post(engine, "rd", None, {**BOX, "n": 0})[1]["tuples"]) == 1

    def test_rd_and_rdp_resume_after_a_since_cursor(self) -> None:
        engine, _, _ = _two()
        ids = [engine.deliver("i101", "i900", f"m{n}") for n in range(4)]
        first = _post(engine, "rd", None, {**BOX, "n": 2})[1]["tuples"]
        cursor = {"created_at": first[-1]["created_at"], "id": first[-1]["id"]}
        for op in ("rd", "rdp"):
            assert [t["id"] for t in _post(engine, op, None, {**BOX, "n": 9, "since": cursor})[1]["tuples"]] == ids[2:]
        newest = _post(engine, "rd", None, {**BOX, "n": 9, "since": cursor, "order": "desc"})[1]["tuples"]
        assert [t["id"] for t in newest] == ids[2:][::-1]
        assert len(_post(engine, "rd", None, {**BOX, "n": 9, "since": {"created_at": cursor["created_at"]}})[1]["tuples"]) == 4  # half a cursor is none


# -- 5. the session routes (SessionTokenHandler) ------------------------------------------------------------------------


class TestSessions:
    def test_start_mints_a_session_token_for_the_session_id_with_the_default_or_asked_life(self) -> None:
        engine = _engine()
        code, body = engine.handle("POST", "/v1/sessions/start", None, {"session_id": "s-1"})
        assert code == 200 and set(body) == {"session_token", "session_id", "expires_in_seconds"}
        assert (body["session_id"], body["expires_in_seconds"]) == ("s-1", 86_400) and body["session_token"]
        again = engine.handle("POST", "/v1/sessions/start", None, {"session_id": "s-2", "ttl_seconds": 90})[1]
        assert again["expires_in_seconds"] == 90 and again["session_token"] != body["session_token"]
        assert [r.path for r in engine.requests] == ["/v1/sessions/start"] * 2 and not engine.unrouted

    def test_a_missing_or_blank_session_id_is_400(self) -> None:
        engine = _engine()
        for body in ({}, {"session_id": ""}, {"session_id": "  "}, {"session_id": 7}):
            assert engine.handle("POST", "/v1/sessions/start", None, body) == (
                400, {"error": "missing required string field: session_id"})

    def test_close_answers_how_many_tokens_it_deleted(self) -> None:
        engine = _engine()
        engine.handle("POST", "/v1/sessions/start", None, {"session_id": "s-1"})
        assert engine.handle("POST", "/v1/sessions/close", None, {"session_id": "s-1"}) == (200, {"closed": 1})
        assert engine.handle("POST", "/v1/sessions/close", None, {"session_id": "s-1"}) == (200, {"closed": 0})
        assert engine.handle("POST", "/v1/sessions/close", None, {})[0] == 400

    def test_a_get_is_405_an_other_path_is_404_and_a_down_engine_is_503(self) -> None:
        engine = _engine()
        assert engine.handle("GET", "/v1/sessions/start", None) == (405, {"error": "method not allowed"})
        assert engine.handle("POST", "/v1/sessions/other", None, {}) == (404, {"error": "not found"})
        engine.down = True
        assert engine.handle("POST", "/v1/sessions/start", None, {"session_id": "s"})[0] == 503


# -- 7. an expired identity token (AuthFilter) --------------------------------------------------------------------------


class TestExpiredToken:
    def test_an_expired_token_is_a_401_unauthorized_except_on_the_bind_and_renew_routes_where_it_is_ignored(self) -> None:
        clock = FakeClock()
        engine = _engine(clock)
        token = _held_by(engine, PROC_A)["identity_token"]
        clock.step(LIFE)
        assert engine.handle("POST", "/v1/tuples/out", token, {}) == (401, {"error": "unauthorized"})
        assert engine.handle("POST", "/v1/tuples/in", token, {**BOX, "claimant": "i101"})[0] == 401
        assert engine.handle("POST", "/v1/identity/i101/renew", token, {})[0] == 200
        code, view = engine.handle("POST", "/v1/identity/i101/bind", token, {"event": "resume", "expected_generation": 1, **PROC_A})
        assert code == 200 and view["id"] == "i101"
        assert engine.handle("POST", "/v1/tuples/out", "never-issued", {}) == (401, {"error": "unauthorized"})
        assert engine.handle("POST", "/v1/identity/i101/renew", "never-issued", {})[0] == 200

    def test_the_two_renew_routes_answer_their_own_shapes(self) -> None:
        clock = FakeClock()
        engine = _engine(clock)
        owner = _mint(engine)
        _, claim_id = _claimed(engine, owner)
        clock.step(100)
        code, renewed = _post(engine, "renew", owner["identity_token"], {"claim_id": claim_id, "claimant": "i101", "lease_s": 30})
        assert code == 200 and renewed == {"lease_until": (engine_mod._EPOCH + timedelta(seconds=130)).isoformat(timespec="microseconds")}
        assert engine.handle("POST", "/v1/identity/i101/renew", owner["identity_token"], {}) == (200, {"ok": True})


# -- 8. what the engine fences, requires and refuses (IdentityFence.mailboxOwner, TupleHandler.requireString, claimOnce) --------


class TestFenceScope:
    def test_only_a_mailbox_of_an_identity_is_fenced_not_any_address(self) -> None:
        """``IdentityFence.mailboxOwner`` is ``mailbox/i<digits>`` and nothing else: a claim id of any other mailbox needs no token."""
        engine, _, _ = _two()
        engine.deliver("alice", "i900", "to a name, not an identity")
        taken = _post(engine, "in", None, {"subspace": "mailbox/alice", "keys_pattern": {"to": "alice"}, "claimant": "c1", "lease_s": 30})[1]
        assert taken["tuple"]["subspace"] == "mailbox/alice"
        for op in ("renew", "ack"):
            code, body = _post(engine, op, None, {"claim_id": taken["claim_id"], "claimant": "c1", "lease_s": 30})
            assert code == 200, (op, body)
        assert engine.mail[0].state == "acked"

    @pytest.mark.parametrize("address", ["i7x", "I7", "i", "i7/extra", "agent-i7"])
    def test_an_address_that_is_not_i_and_digits_is_no_identity_either(self, address: str) -> None:
        engine, _, _ = _two()
        engine.deliver(address, "i900", "x")
        taken = _post(engine, "in", None, {"subspace": f"mailbox/{address}", "keys_pattern": {"to": address}, "claimant": "c1", "lease_s": 30})[1]
        assert taken["claim_id"] and _post(engine, "ack", None, {"claim_id": taken["claim_id"], "claimant": "c1"})[0] == 200


class TestRequiredFields:
    @pytest.mark.parametrize("body, missing", [
        ({}, "claim_id"), ({"claim_id": ""}, "claim_id"), ({"claim_id": "  "}, "claim_id"), ({"claim_id": 7}, "claim_id"),
        ({"claim_id": "c"}, "claimant"), ({"claim_id": "c", "claimant": ""}, "claimant"), ({"claim_id": "c", "claimant": " "}, "claimant"),
        ({"claim_id": "c", "claimant": None}, "claimant"), ({"claim_id": "c", "claimant": 3}, "claimant"),
    ])
    @pytest.mark.parametrize("op", ["ack", "nack", "renew", "release"])
    def test_a_missing_or_blank_claim_id_or_claimant_is_400_naming_the_field(self, op: str, body: dict[str, Any], missing: str) -> None:
        engine, _, _ = _two()
        assert _post(engine, op, None, {**body, "lease_s": 30}) == (400, {"error": f"{missing} required"})

    def test_ack_judges_both_fields_before_the_fence_and_the_others_judge_the_claimant_after_it(self) -> None:
        engine, owner, _ = _two()
        _, claim_id = _claimed(engine, owner)
        assert _post(engine, "ack", None, {"claim_id": claim_id})[1] == {"error": "claimant required"}
        for op in ("nack", "renew", "release"):  # the claim id is read for the fence; the claimant only after it
            assert _post(engine, op, None, {"claim_id": claim_id})[1]["error"] == "identity_token_required"
            assert _post(engine, op, owner["identity_token"], {"claim_id": claim_id}) == (400, {"error": "claimant required"})
        assert _post(engine, "renew", owner["identity_token"], {"claim_id": claim_id, "claimant": "i101"}) == (400, {"error": "lease_s required"})
        assert engine.mail[0].state == "claimed"

    @pytest.mark.parametrize("op", ["in", "inp"])
    @pytest.mark.parametrize("body, missing", [
        ({"keys_pattern": {"to": "i101"}, "claimant": "i101"}, "subspace"), ({"subspace": " ", "claimant": "i101"}, "subspace"),
        ({"subspace": "mailbox/i101"}, "claimant"), ({"subspace": "mailbox/i101", "claimant": ""}, "claimant"),
        ({"subspace": "mailbox/i101", "claimant": 5}, "claimant"),
    ])
    def test_a_claim_without_a_subspace_or_a_claimant_is_400_before_the_fence(self, op: str, body: dict[str, Any], missing: str) -> None:
        engine, _, _ = _two()
        engine.deliver("i101", "i900", "x")
        assert _post(engine, op, None, body) == (400, {"error": f"{missing} required"})  # no token, yet 400 and not 403: judged first
        assert engine.mail[0].state == "pending"


class TestPinnedKey:
    @pytest.mark.parametrize("op", ["in", "inp"])
    @pytest.mark.parametrize("pattern", [{}, None, {"to": ""}, {"to": "  "}, {"topic": "any"}, {"to": None}])
    def test_a_claim_whose_pattern_lacks_the_pinned_key_is_a_400_schema_violation(self, op: str, pattern: dict[str, Any] | None) -> None:
        engine, owner, _ = _two()
        engine.deliver("i101", "i900", "x")
        body = {"subspace": "mailbox/i101", "claimant": "i101", "lease_s": 30, **({} if pattern is None else {"keys_pattern": pattern})}
        assert _post(engine, op, owner["identity_token"], body) == (
            400, {"error": "SchemaViolation", "detail": "field 'to': missing pinned key for in/inp match"})
        assert engine.mail[0].state == "pending"

    def test_the_fence_comes_first_and_a_read_needs_no_pinned_key(self) -> None:
        engine, owner, other = _two()
        engine.deliver("i101", "i900", "x")
        body = {"subspace": "mailbox/i101", "keys_pattern": {}, "claimant": "i101", "lease_s": 30}
        assert _post(engine, "in", other["identity_token"], body)[1]["error"] == "not_owner"
        assert _post(engine, "in", None, body)[1]["error"] == "identity_token_required"
        assert len(_post(engine, "rd", None, {"subspace": "mailbox/i101", "keys_pattern": {}})[1]["tuples"]) == 1


class TestSendAnswer:
    def test_an_out_answers_only_the_id_as_the_engine_does(self) -> None:
        engine, owner, _ = _two()
        code, body = _post(engine, "out", owner["identity_token"], {"subspace": "mailbox/i102", "keys": {"to": "i102"}, "body": "hi"})
        assert (code, body) == (200, {"id": engine.mail[0].id})


# -- 9. the T1 list route (ScratchHandler.handleList) -------------------------------------------------------------------


class TestT1List:
    def test_a_list_of_a_session_answers_its_entries_and_a_session_with_none_answers_an_empty_list(self) -> None:
        engine = _engine()
        assert engine.handle("POST", "/v1/t1/list", None, {"session_id": "s-1"}) == (200, {"entries": []})
        assert engine.requests[-1].path == "/v1/t1/list" and engine.requests[-1].body == {"session_id": "s-1"} and not engine.unrouted

    @pytest.mark.parametrize("body", [{}, {"session_id": ""}, {"session_id": "  "}, {"session_id": None}])
    def test_a_missing_or_blank_session_id_is_400(self, body: dict[str, Any]) -> None:
        assert _engine().handle("POST", "/v1/t1/list", None, body) == (400, {"error": "missing required field: session_id"})

    def test_a_get_is_405_and_another_t1_route_is_still_not_served_and_is_listed(self) -> None:
        engine = _engine()
        assert engine.handle("GET", "/v1/t1/list", None) == (405, {"error": "method not allowed"})
        assert engine.handle("POST", "/v1/t1/put", None, {"id": "x", "session_id": "s", "content": "c"})[0] == 404
        assert engine.unrouted == ["POST /v1/t1/put"]

    def test_the_route_answers_503_when_the_engine_is_down_and_401_for_an_expired_token(self) -> None:
        clock = FakeClock()
        engine = _engine(clock)
        token = _mint(engine)["identity_token"]
        clock.step(LIFE)
        assert engine.handle("POST", "/v1/t1/list", token, {"session_id": "s"}) == (401, {"error": "unauthorized"})
        engine.down = True
        assert engine.handle("POST", "/v1/t1/list", None, {"session_id": "s"})[0] == 503


# -- 6. the fixture server's own calls ----------------------------------------------------------------------------------


def _server(engine: engine_mod.StubIdentityEngine, tmp_path: Path) -> mcp_mod.McpStdio:
    env = {"PATH": os.environ.get("PATH", ""), "NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(engine.port), "STUB_READ_DEADLINE": "0.4",
           "HOME": str(tmp_path / "home"), "NEXUS_CONFIG_DIR": str(tmp_path / "nexus-config")}
    server = mcp_mod.McpStdio([sys.executable, str(STUB)], env, tmp_path)
    server.initialize()
    return server


def _call(server: mcp_mod.McpStdio, name: str, **args: Any) -> dict[str, Any]:
    return server.reply(server.call_async(name, args, meta={"threadId": THREAD}), 10)


class TestFixtureServerCalls:
    def test_tuple_rd_sends_no_identity_token_as_the_real_client_does(self, tmp_path: Path) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0) as engine, _server(engine, tmp_path) as server:
            engine.know("i555")  # a seat nobody holds: the engine refuses mail to an id it has no record of
            me = json.loads(mcp_mod.tool_text(_call(server, "mailbox_send", to="i555", body="x")))["from"]
            seeded = engine.deliver(me, "i900", "to me")
            read = _call(server, "tuple_rd", subspace=f"mailbox/{me}", keys_pattern={"to": me}, n=3)
            assert seeded in mcp_mod.tool_text(read) and not read["isError"]
            rd = [r for r in engine.requests if r.path == "/v1/tuples/rd"]
            sends = [r for r in engine.requests if r.path == "/v1/tuples/out"]
            assert len(rd) == 1 and rd[0].token is None  # a read is never fenced, so the client sends no token
            assert sends[0].token is not None  # a send carries one (the stamp)

    def test_a_drifted_answer_of_the_engine_fails_loud_and_an_empty_read_still_answers(self, tmp_path: Path) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0) as engine, _server(engine, tmp_path) as server:
            engine.know("i555")  # a seat nobody holds: the engine refuses mail to an id it has no record of
            _call(server, "mailbox_send", to="i555", body="x")
            real = engine.handle

            def drifted(method: str, path: str, token: str | None, body: Any = None) -> tuple[int, dict[str, Any]]:
                if path == "/v1/tuples/rd":
                    return 200, {"rows": []}
                if path == "/v1/tuples/in":
                    return 200, {"row": None, "claim_id": None}
                return real(method, path, token, body)

            engine.handle = drifted  # type: ignore[method-assign]
            rd = _call(server, "tuple_rd", subspace="mailbox/i101", keys_pattern={"to": "i101"})
            assert rd["isError"] and "KeyError" in mcp_mod.tool_text(rd)
            claim = _call(server, "tuple_in", subspace="mailbox/i101", keys_pattern={"to": "i101"}, claimant="i101", lease_s=30)
            assert claim["isError"] and "KeyError" in mcp_mod.tool_text(claim)
            engine.handle = real  # type: ignore[method-assign]
            assert mcp_mod.tool_text(_call(server, "tuple_rd", subspace="mailbox/i101", keys_pattern={"to": "i101"})) == "[]"

    def test_the_ack_must_say_acked(self, tmp_path: Path) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0) as engine, _server(engine, tmp_path) as server:
            engine.know("i555")  # a seat nobody holds: the engine refuses mail to an id it has no record of
            me = json.loads(mcp_mod.tool_text(_call(server, "mailbox_send", to="i555", body="x")))["from"]
            engine.deliver(me, "i900", "to me")
            claim = json.loads(mcp_mod.tool_text(_call(
                server, "tuple_in", subspace=f"mailbox/{me}", keys_pattern={"to": me}, claimant=me, lease_s=30)))
            real = engine.handle
            engine.handle = lambda m, p, t, b=None: (200, {"ok": True}) if p == "/v1/tuples/ack" else real(m, p, t, b)  # type: ignore[method-assign]
            assert _call(server, "tuple_ack", claim_id=claim["claim_id"], claimant=me)["isError"]
            engine.handle = real  # type: ignore[method-assign]
            ok = _call(server, "tuple_ack", claim_id=claim["claim_id"], claimant=me)
            assert not ok["isError"] and mcp_mod.tool_text(ok) == "acked"

    def test_over_a_socket_a_fence_refusal_is_the_403_body_the_engine_sends(self) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0) as engine:
            request = urllib.request.Request(f"http://127.0.0.1:{engine.port}/v1/tuples/mailbox_peek", data=b"{}", method="POST")
            with pytest.raises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            assert caught.value.code == 403 and b"identity_token_required" in caught.value.read()

    def test_a_send_reports_the_id_the_engine_answers_and_an_answer_without_one_fails_loud(self, tmp_path: Path) -> None:
        with engine_mod.StubIdentityEngine(life_s=LIFE, hold_s=5.0) as engine, _server(engine, tmp_path) as server:
            engine.know("i555")  # a seat nobody holds: the engine refuses mail to an id it has no record of
            sent = json.loads(mcp_mod.tool_text(_call(server, "mailbox_send", to="i555", body="x")))
            assert sent["tuple_id"] == engine.mail[0].id
            real = engine.handle
            engine.handle = lambda m, p, t, b=None: (200, {"tuple_id": "t-1"}) if p == "/v1/tuples/out" else real(m, p, t, b)  # type: ignore[method-assign]
            drifted = _call(server, "mailbox_send", to="i555", body="y")
            assert drifted["isError"] and "KeyError" in mcp_mod.tool_text(drifted)


# -- 7. the authorization pause and supersession of a binding (RDR-268 Step 16: a stale binding yields no data) -----------------


class TestSupersededBinding:
    def test_a_read_paused_after_its_token_check_answers_its_rows_when_nothing_supersedes_the_binding(self) -> None:
        engine, owner, _ = _two()
        msg = engine.deliver("i101", "i900", "hello")
        engine.pause_reads(1)
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", owner["identity_token"], {})[0] == engine_mod.HELD_AUTH
        assert engine.paused_reads() == 1
        code, out = engine.finish_read(owner["identity_token"], {})
        assert code == 200 and [m["id"] for m in out["messages"]] == [msg]
        assert engine.pending("i101")[0].id == msg  # a read consumes nothing

    def test_a_read_whose_binding_is_superseded_between_the_token_check_and_the_final_check_yields_no_rows(self) -> None:
        engine, owner, _ = _two()
        engine.deliver("i101", "i900", "hello")
        engine.pause_reads(1)
        engine.handle("POST", "/v1/tuples/mailbox_peek", owner["identity_token"], {})
        engine.supersede("i101")  # the binding is superseded after the token check and before the final authorization check
        code, out = engine.finish_read(owner["identity_token"], {})
        assert (code, out.get("error")) == (409, "generation_superseded")  # the engine's fence: the token is for the old generation
        assert "messages" not in out and engine.pending("i101")  # no rows, and the mail stays pending

    def test_a_superseded_token_is_refused_on_every_later_read_and_the_identity_can_bind_again(self) -> None:
        engine, owner, _ = _two()
        engine.deliver("i101", "i900", "hello")
        engine.supersede("i101")
        code, out = engine.handle("POST", "/v1/tuples/mailbox_peek", owner["identity_token"], {})
        assert (code, out.get("error")) == (409, "generation_superseded")
        assert engine.handle("POST", "/v1/identity/i101/bind", owner["identity_token"],
                             {"event": "resume", "expected_generation": 2, **PROC_B})[0] == 409  # held by the superseder
        code, view = engine.handle("POST", "/v1/identity/i101/bind", owner["identity_token"],
                                   {"event": "takeover", "session_id": "s-new", "expected_generation": 2, **PROC_B})
        assert code == 200 and view["identity_token"] != owner["identity_token"]
        code, out = engine.handle("POST", "/v1/tuples/mailbox_peek", view["identity_token"], {})
        assert code == 200 and len(out["messages"]) == 1

    def test_a_pause_with_no_superseding_read_is_not_taken_by_a_read_without_a_token(self) -> None:
        engine, _, _ = _two()
        engine.pause_reads(1)
        assert engine.handle("POST", "/v1/tuples/mailbox_peek", None, {})[0] == 403
        assert engine.paused_reads() == 0 and engine.pause_reads_left() == 1  # the pause is kept for the next authorized read


class TestSessionIndex:
    """The engine's session index (``IdentityRepository.lookupSession``): a bind or create that names a session id is found by
    ``GET /v1/identity/sessions/<id>``, and the identity is then shown and bound again (the resume of an unloaded thread)."""

    def test_a_session_named_at_a_mint_is_found_shown_and_bound_again(self) -> None:
        engine = _engine()
        sid = "41937a32-2e15-5bb2-859e-376db7070014"
        owner = engine.handle("POST", "/v1/identity", None, {"bind": {**PROC_A, "session_id": sid}})[1]
        assert owner["id"] == "i101" and owner["generation"] == 1
        code, found = engine.handle("GET", f"/v1/identity/sessions/{sid}", None, None)
        assert code == 200 and found["identity"] == "i101" and found["session_id"] == sid and found["state"] == "live"
        code, shown = engine.handle("GET", "/v1/identity/i101", None, None)
        assert code == 200 and shown["kind"] == "ephemeral" and shown["state"] == "live"
        code, bound = engine.handle("POST", "/v1/identity/i101/bind", None, {"event": "resume", "expected_generation": 1, **PROC_A, "session_id": sid})
        assert code == 200 and bound["id"] == "i101" and bound["identity_token"]

    def test_a_session_nobody_named_is_404_unknown_session_and_an_unknown_identity_is_404(self) -> None:
        engine, _, _ = _two()
        code, body = engine.handle("GET", "/v1/identity/sessions/never-bound", None, None)
        assert code == 404 and body["error"] == "unknown_session"
        assert engine.handle("GET", "/v1/identity/i998", None, None)[0] == 404

    def test_a_seat_the_fence_takes_mail_for_is_shown_and_an_identity_with_no_record_is_not(self) -> None:
        """One record table answers both routes, as in the engine: the send check (``identity_is_unknown``) reads the show
        route, so a seat shown as 404 while its mailbox takes mail made every send to it a refusal (nexus-fban1)."""
        engine = _engine()
        engine.know("i500")
        for seat in ("i999", "i500"):
            code, shown = engine.handle("GET", f"/v1/identity/{seat}", None, None)
            assert (code, shown["kind"], shown["state"], shown["generation"]) == (200, "seat", "unheld", 0)
            assert engine._unknown_target({"subspace": f"mailbox/{seat}"}) is None
        assert engine.handle("GET", "/v1/identity/i998", None, None) == (
            404, {"error": "unknown_identity", "message": "no identity i998", "identity": "i998"})
        assert engine._unknown_target({"subspace": "mailbox/i998"})[0] == 404

    def test_a_create_names_its_session_under_bind(self) -> None:
        engine = _engine()
        view = engine.handle("POST", "/v1/identity", None, {"kind": "ephemeral", "bind": {**PROC_A, "session_id": "sid-create"}})[1]
        code, found = engine.handle("GET", "/v1/identity/sessions/sid-create", None, None)
        assert code == 200 and found["identity"] == view["id"] == "i101"


class TestGenerationFence:
    """The stand-in keeps a generation and a holder per identity, as ``IdentityRepository.acquire`` does: a start from the holder
    process at the current generation reissues a token at that generation; a start from another holder, or at a stale generation,
    is refused (409 ``held`` / ``generation_conflict``). A supersede is another holder taking the identity over."""

    def _minted(self) -> tuple[StubIdentityEngine, dict[str, Any]]:
        engine = _engine()
        code, view = engine.handle("POST", "/v1/identity", None, {"thread": "T-fence", **EVIDENCE_A})
        assert code == 200 and view["generation"] == 1
        return engine, view

    def test_a_start_from_the_holder_at_the_current_generation_reissues_without_a_new_generation(self) -> None:
        engine, view = self._minted()
        code, again = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                    {"event": "start", "thread": "T-fence", "expected_generation": 1, **EVIDENCE_A})
        assert code == 200 and again["generation"] == 1 and again["identity_token"] != view["identity_token"]

    def test_a_start_from_another_holder_is_held(self) -> None:
        engine, view = self._minted()
        code, body = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "start", "thread": "T-other", "expected_generation": 1, **PROC_B})
        assert code == 409 and body["error"] == "held"

    def test_a_superseded_identity_is_not_rebound_by_its_old_holder_at_the_old_generation(self) -> None:
        engine, view = self._minted()
        engine.supersede(view["id"])
        code, body = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "start", "thread": "T-fence", "expected_generation": 1, **EVIDENCE_A})
        assert code == 409 and body["error"] in ("held", "generation_conflict")

    def test_a_stale_expected_generation_is_a_generation_conflict(self) -> None:
        engine, view = self._minted()
        engine.supersede(view["id"])
        code, body = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "start", "thread": "T-fence", "expected_generation": 9, **EVIDENCE_A})
        assert code == 409 and body["error"] == "generation_conflict"

    def test_the_view_and_the_session_lookup_report_the_generation_and_liveness(self) -> None:
        engine, view = self._minted()
        sid = engine_mod._session_named({"thread": "T-fence"})
        code, found = engine.handle("GET", f"/v1/identity/sessions/{sid}", None, None)
        assert code == 200 and found["liveness"] == "live" and found["generation"] == found["current_generation"] == 1
        engine.supersede(view["id"])
        assert engine.handle("GET", f"/v1/identity/{view['id']}", None, None)[1]["generation"] == 2
        code, found = engine.handle("GET", f"/v1/identity/sessions/{sid}", None, None)
        assert found["generation"] == 1 and found["current_generation"] == 2  # the sender's stamp is an old generation now


# -- 7. the bind rules of IdentityRepository.bind and the token fence of IdentityFence.owner ---------------------------------

PROC_A = {"session_id": "s-a", "host": "host-a", "pid": 10, "started_at": 1_000, "proc_start": "2026-12-18T10:00:00Z"}
PROC_B = {"session_id": "s-b", "host": "host-b", "pid": 20, "started_at": 2_000, "proc_start": "2026-12-18T10:05:00Z"}
EVIDENCE_A = {k: v for k, v in PROC_A.items() if k != "session_id"}  # the holder as the engine stores it: no session


def _held_by(engine: engine_mod.StubIdentityEngine, proc: dict[str, Any]) -> dict[str, Any]:
    """An identity minted with process evidence, so its holder is that process."""
    code, view = engine.handle("POST", "/v1/identity", None, {"event": "start", **proc})
    assert code == 200
    return view


class TestBindRules:
    def test_a_bind_without_an_expected_generation_is_400_missing_generation(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        assert engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "resume", **PROC_A}) == (
            400, {"error": "missing_generation", "message": "expected_generation is required"})

    def test_an_unknown_event_is_400_and_an_unknown_identity_is_404_with_nothing_created(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        assert engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "nap", "expected_generation": 1})[0] == 400
        code, body = engine.handle("POST", "/v1/identity/i998/bind", None, {"event": "resume", "expected_generation": 1, **PROC_A})
        assert code == 404 and body["error"] == "unknown_identity"
        assert engine.handle("GET", "/v1/identity/i998", None, None)[0] == 404  # not created by the bind

    def test_the_holder_process_resuming_is_a_no_op_at_the_same_generation(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, again = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                    {"event": "resume", "expected_generation": 1, **PROC_A})
        assert code == 200 and again["generation"] == 1

    def test_another_process_resuming_a_held_identity_is_409_held(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, body = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "resume", "expected_generation": 1, **PROC_B})
        assert (code, body["error"]) == (409, "held")

    def test_a_holder_gone_verdict_naming_the_holder_takes_the_seat_at_a_new_generation(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, took = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "resume", "expected_generation": 1, "holder_gone": PROC_A, **PROC_B})
        assert code == 200 and took["generation"] == 2

    def test_a_holder_gone_verdict_naming_another_process_is_409_holder_mismatch(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, body = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "resume", "expected_generation": 1, "holder_gone": PROC_B, **PROC_B})
        assert (code, body["error"]) == (409, "holder_mismatch")

    def test_a_takeover_by_the_holder_process_is_a_no_op(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, took = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "takeover", "expected_generation": 1, **PROC_A})
        assert code == 200 and took["generation"] == 1

    def test_a_stale_expected_generation_is_superseded_for_a_holder_event_and_a_conflict_otherwise(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        engine.supersede(view["id"])  # generation 2 now
        refresh = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "refresh", "expected_generation": 1, **PROC_A})
        assert (refresh[0], refresh[1]["error"]) == (409, "generation_superseded")
        start = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "start", "expected_generation": 1, **PROC_A})
        assert (start[0], start[1]["error"]) == (409, "generation_conflict")

    def test_end_frees_the_holder_so_a_refresh_is_identity_not_held(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        assert engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "end", "expected_generation": 1, **PROC_A})[0] == 200
        code, body = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "refresh", "expected_generation": 1, **PROC_A})
        assert (code, body["error"]) == (409, "identity_not_held")


class TestRevokedIdentityFence:
    def test_a_read_whose_identity_ended_before_the_final_check_is_409_identity_not_held_and_yields_no_rows(self) -> None:
        engine, owner, _ = _two()
        engine.deliver("i101", "i900", "hello")
        engine.pause_reads(1)
        engine.handle("POST", "/v1/tuples/mailbox_peek", owner["identity_token"], {})
        engine.end_identity("i101")  # the seat is ended: no process holds it, so the token fences nothing
        code, out = engine.finish_read(owner["identity_token"], {})
        assert (code, out.get("error")) == (409, "identity_not_held")
        assert "messages" not in out and engine.pending("i101")

    def test_a_released_identity_refuses_a_later_read_with_identity_not_held(self) -> None:
        engine, owner, _ = _two()
        engine.release_identity("i101")
        code, out = engine.handle("POST", "/v1/tuples/mailbox_peek", owner["identity_token"], {})
        assert (code, out.get("error")) == (409, "identity_not_held")


class TestShowReportsTheHolder:
    """``GET /v1/identity/<id>`` answers the holder the product's resume path reads (``binder._holder_gone``)."""

    def test_show_carries_the_holder_process_and_its_state(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, shown = engine.handle("GET", f"/v1/identity/{view['id']}", None, None)
        assert code == 200
        assert shown["state"] == "live" and shown["generation"] == 1
        assert shown["holder"] == EVIDENCE_A

    def test_show_after_an_end_has_no_holder_and_state_ended(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "end", "expected_generation": 1})
        _, shown = engine.handle("GET", f"/v1/identity/{view['id']}", None, None)
        assert shown["state"] == "ended" and shown["holder"] is None

    def test_the_held_body_names_the_holder_as_the_engine_does(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, body = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                   {"event": "resume", "expected_generation": 1, **PROC_B})
        assert (code, body["error"]) == (409, "held")
        assert body["holder"] == EVIDENCE_A


class TestProductResumePathMeetsTheStandIn:
    """The product's own ``SessionBinder`` resume, over HTTP to the stand-in: a gone holder's seat is taken at generation 2."""

    def _binder(self, engine: engine_mod.StubIdentityEngine, procs: Any, tmp_path: Path) -> SessionBinder:

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            # the tenant credential is not a token the stand-in issued; the stand-in answers the identity routes without one
            code, out = engine.handle(request.method, request.url.path, None, body)
            return httpx.Response(code, json=out)

        client = IdentityClient("http://engine.test", "bearer", http=httpx.Client(transport=httpx.MockTransport(handler)))
        return SessionBinder(client=client, procs=procs, identity_dir=tmp_path / "identity", allow_privileged=True)

    def test_a_resume_whose_holder_process_is_gone_takes_the_seat_at_generation_2(self, tmp_path: Path) -> None:

        engine = _engine()
        procs = FakeProcesses(tmp_path / "sessions", host=PROC_A["host"])
        procs.start(20, "2026-12-18T10:05:00Z", session_id="s-a")  # the resuming process is alive; holder pid 10 is not
        code, minted = engine.handle("POST", "/v1/identity", None, {"event": "start", **PROC_A})
        assert code == 200

        entry = read_registry_entry(20, procs.sessions_dir)
        assert entry is not None
        facts = LaunchFacts(source="resume", session_id="s-a", host=procs.host, claude_pid=20,
                            proc_start=normalise_instant(procs.os_start(20)), started_at=entry.started_at)
        outcome = self._binder(engine, procs, tmp_path).bind(facts)
        assert outcome.action != "pending", outcome
        assert engine._holders[minted["id"]]["generation"] == 2
        assert engine._holders[minted["id"]]["evidence"]["pid"] == 20  # the resuming process now holds the seat


class TestMissingEvidence:
    """``IdentityRepository.acquire`` and ``createEphemeral`` refuse evidence without the session, host, pid or started_at (400)."""

    @pytest.mark.parametrize("field", ["session_id", "host", "pid", "started_at"])
    @pytest.mark.parametrize("event", ["start", "resume", "takeover"])
    def test_a_process_bind_missing_a_field_is_400_missing_evidence(self, event: str, field: str) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        body = {"event": event, "expected_generation": 1, **PROC_A}
        del body[field]
        assert engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, body) == (
            400, {"error": "missing_evidence", "message": f"{event} needs {field}"})

    @pytest.mark.parametrize("field", ["session_id", "host", "pid", "started_at"])
    def test_a_mint_missing_a_field_is_400_missing_evidence(self, field: str) -> None:
        engine = _engine()
        body = dict(PROC_A)
        del body[field]
        code, out = engine.handle("POST", "/v1/identity", None, body)
        assert (code, out["error"]) == (400, "missing_evidence")
        assert engine.issued == []  # nothing was minted

    @pytest.mark.parametrize("event", ["clear", "fork"])
    def test_a_clear_or_fork_without_a_session_is_400_missing_evidence(self, event: str) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        code, out = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                  {"event": event, "expected_generation": 1, "host": "host-a", "pid": 10, "started_at": 1_000})
        assert (code, out["error"]) == (400, "missing_evidence")

    def test_an_end_on_an_unheld_identity_is_409_identity_not_held(self) -> None:
        engine = _engine()
        view = _held_by(engine, PROC_A)
        engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "release", "expected_generation": 1})
        code, out = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "end", "expected_generation": 1})
        assert (code, out["error"]) == (409, "identity_not_held")


def test_a_child_started_without_home_or_config_dir_gets_the_sandbox_values(tmp_path: Path) -> None:
    """McpStdio gives a child with no HOME or NEXUS_CONFIG_DIR the run's own directories under cwd, never the real ones."""
    out = tmp_path / "env.txt"
    script = f"import os, pathlib; pathlib.Path({str(out)!r}).write_text(os.environ['HOME'] + '|' + os.environ['NEXUS_CONFIG_DIR'])"
    server = mcp_mod.McpStdio([sys.executable, "-c", script], {"PATH": os.environ.get("PATH", "")}, tmp_path)
    assert server.proc.wait(timeout=30) == 0
    assert out.read_text() == f"{tmp_path / 'home'}|{tmp_path / 'nexus-config'}"


# -- a Codex thread's bind of its indexed ephemeral identity (IdentityHandler bind-ephemeral-thread, nexus-5movx) ---------------


class TestEphemeralThreadBind:
    def test_the_holding_session_takes_its_identity_up_after_the_token_lapses_and_the_oracle_counts_it(self) -> None:
        clock = FakeClock()
        engine = _engine(clock)
        body = _mint_body()
        minted = engine.handle("POST", "/v1/identity", None, body)[1]
        clock.step(LIFE)
        route = f"/v1/identity/{minted['id']}/bind-ephemeral-thread"
        assert engine.handle("POST", route, minted["identity_token"], {"event": "start", "expected_generation": 1, **body}) == (
            401, {"error": "unauthorized"})  # not on AuthFilter's expired-token list, unlike bind and renew
        code, view = engine.handle("POST", route, None, {"event": "start", "expected_generation": 1, **body})
        assert code == 200 and view["id"] == minted["id"] and view["generation"] == 1 and view["identity_token"]
        assert engine.requests[-1].binds(minted["id"]) and engine.requests[-1].event == "start"
        assert not engine.unrouted

    def test_another_session_a_bad_event_and_a_seat_are_refused(self) -> None:
        engine = _engine()
        body = _mint_body()
        minted = engine.handle("POST", "/v1/identity", None, body)[1]
        route = f"/v1/identity/{minted['id']}/bind-ephemeral-thread"
        other = {**body, "session_id": "s-not-indexed"}
        assert engine.handle("POST", route, None, {"event": "start", "expected_generation": 1, **other})[1]["error"] == "binding_changed"
        assert engine.handle("POST", route, None, {"event": "refresh", "expected_generation": 1, **body})[1]["error"] == "bad_event"
        assert engine.handle("POST", route, None, {"event": "start", "expected_generation": 7, **body})[1]["error"] == "generation_conflict"
        seat = engine.handle("POST", "/v1/identity/i999/bind-ephemeral-thread", None, {"event": "start", "expected_generation": 0, **body})
        assert seat[0] == 409 and seat[1]["error"] == "binding_changed"
