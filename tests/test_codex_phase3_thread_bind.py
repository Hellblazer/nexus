# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-fban1; scripts/codex/phase3_engine.py; scripts/codex/phase3_lapse.py; scripts/codex/phase3_requests.py
# class: U
"""The Phase 3 stand-in serves a Codex thread's binds as the engine does (nexus-fban1).

``bind-ephemeral-thread`` and ``release-thread`` are ``IdentityHandler``'s routes for a thread's ephemeral identity (nexus-5movx):
``IdentityRepository.bind`` with ``expectedKind`` ``ephemeral``, checked in the engine's order (event, generation, record, the
generation itself, the thread preconditions, then each event's evidence). Each test here is decided by one clause, so removing that
clause from the stand-in turns it red. Sources: ``IdentityHandler``, ``IdentityRepository`` (``bind``, ``acquire``, ``keep``,
``releaseEphemeral``, ``requireIndex``) and ``AuthFilter`` under ``service/src/main/java/dev/nexus/service``.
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_engine as engine_mod  # noqa: E402
import phase3_requests as reqs  # noqa: E402

LIFE = 3600.0
_N = itertools.count(1)
CHANGED = (409, "binding_changed")


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _process(session: str | None = None) -> dict[str, Any]:
    """Process evidence for one fresh process on host-a, as the product's lease sends it."""
    n = next(_N)
    return {"session_id": session or f"s-thread-{n}", "host": "host-a", "pid": 5000 + n, "started_at": 5000 + n,
            "proc_start": "2026-12-24T10:00:00Z"}


def _thread() -> tuple[engine_mod.StubIdentityEngine, FakeClock, dict[str, Any], dict[str, Any]]:
    """An engine and one identity minted by a thread's process: ``(engine, clock, the mint's view, the process evidence)``."""
    clock = FakeClock()
    engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=clock)
    proc = _process()
    code, view = engine.handle("POST", "/v1/identity", None, {"kind": "thread_initial", "bind": proc})
    assert code == 200 and view["generation"] == 1
    return engine, clock, view, proc


def _thread_bind(engine: engine_mod.StubIdentityEngine, identity: str, body: dict[str, Any], *, token: str | None = None,
                 route: str = "bind-ephemeral-thread") -> tuple[int, dict[str, Any]]:
    return engine.handle("POST", f"/v1/identity/{identity}/{route}", token, body)


def _outcome(answer: tuple[int, dict[str, Any]]) -> tuple[int, Any]:
    return answer[0], answer[1].get("error")


class TestBindEphemeralThread:
    def test_the_holding_session_takes_its_identity_up_after_the_token_lapses_and_the_oracle_counts_it(self) -> None:
        engine, clock, view, proc = _thread()
        clock.now = LIFE
        body = {"event": "start", "expected_generation": 1, **proc}
        assert _thread_bind(engine, view["id"], body, token=view["identity_token"]) == (401, {"error": "unauthorized"})
        code, again = _thread_bind(engine, view["id"], body)
        assert code == 200 and again["id"] == view["id"] and again["generation"] == 1 and again["identity_token"]
        assert engine.requests[-1].binds(view["id"]) and engine.requests[-1].event == "start"
        assert not engine.unrouted

    def test_an_event_other_than_start_or_resume_is_400(self) -> None:
        engine, _, view, proc = _thread()
        assert _outcome(_thread_bind(engine, view["id"], {"event": "refresh", "expected_generation": 1, **proc})) == (400, "bad_event")

    def test_an_ended_identity_is_not_revived(self) -> None:
        """``state`` not unheld and not held: refused, though the session is still indexed to it at this generation."""
        engine, _, view, proc = _thread()
        engine.end_identity(view["id"])
        assert _outcome(_thread_bind(engine, view["id"], {"event": "start", "expected_generation": 1, **proc})) == CHANGED

    def test_a_session_that_no_longer_holds_the_identity_is_refused_though_it_is_still_indexed(self) -> None:
        """The holder-session clause alone: the same process resumes as s2, so s1 stays indexed at generation 1 but holds nothing."""
        engine, _, view, proc = _thread()
        moved = {**proc, "session_id": "s-moved"}
        assert engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "resume", "expected_generation": 1, **moved})[0] == 200
        assert engine.session_index[proc["session_id"]] == view["id"]
        assert _outcome(_thread_bind(engine, view["id"], {"event": "start", "expected_generation": 1, **proc})) == CHANGED

    def test_an_unheld_identity_is_refused_to_a_session_the_index_does_not_name(self) -> None:
        """The session-index clause alone: released, so no holder session to compare; the new session was never indexed."""
        engine, _, view, proc = _thread()
        engine.release_identity(view["id"])
        fresh = {**proc, "session_id": "s-never-indexed"}
        assert _outcome(_thread_bind(engine, view["id"], {"event": "start", "expected_generation": 1, **fresh})) == CHANGED

    def test_a_seat_is_not_ephemeral_and_is_checked_at_its_own_generation(self) -> None:
        engine, _, _, proc = _thread()
        assert _outcome(_thread_bind(engine, "i999", {"event": "start", "expected_generation": 0, **proc})) == CHANGED
        assert _outcome(_thread_bind(engine, "i999", {"event": "start", "expected_generation": 3, **proc})) == (409, "generation_conflict")
        assert _outcome(_thread_bind(engine, "i999", {"event": "start", **proc})) == (400, "missing_generation")
        assert _outcome(_thread_bind(engine, "i998", {"event": "start", "expected_generation": 1, **proc})) == (404, "unknown_identity")

    def test_a_stale_generation_is_409_before_the_evidence_is_read(self) -> None:
        """``IdentityRepository.bind`` compares the generation before ``acquire`` reads the evidence (``requireProcess``)."""
        engine, _, view, _ = _thread()
        assert _outcome(engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "start", "expected_generation": 7})) == (
            409, "generation_conflict")
        assert _outcome(engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": "start", "expected_generation": 1})) == (
            400, "missing_evidence")


class TestKeepMovesTheSession:
    @pytest.mark.parametrize("event", ["clear", "fork"])
    def test_a_clear_or_fork_moves_the_holder_session_and_the_index_to_the_body(self, event: str) -> None:
        """``keep`` sets ``holder_session_id`` and indexes the body's session: afterwards the new session's thread bind passes
        and the old one's is refused."""
        engine, _, view, proc = _thread()
        moved = {**proc, "session_id": f"s-after-{event}"}
        assert engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, {"event": event, "expected_generation": 1, **moved})[0] == 200
        assert engine.session_index[moved["session_id"]] == view["id"]
        assert _thread_bind(engine, view["id"], {"event": "start", "expected_generation": 1, **moved})[0] == 200
        assert _outcome(_thread_bind(engine, view["id"], {"event": "start", "expected_generation": 1, **proc})) == CHANGED


class TestReleaseThread:
    def _release(self, engine: engine_mod.StubIdentityEngine, identity: str, evidence: dict[str, Any], *,
                 token: str | None = None, event: str = "release") -> tuple[int, dict[str, Any]]:
        return _thread_bind(engine, identity, {"event": event, "expected_generation": 1, **evidence}, token=token,
                            route="release-thread")

    def test_the_holding_process_releases_its_identity(self) -> None:
        engine, _, view, proc = _thread()
        code, out = self._release(engine, view["id"], proc, token=view["identity_token"])
        assert code == 200 and out["state"] == "unheld" and out["generation"] == 1
        assert not engine.unrouted

    def test_another_event_is_400_expected_release(self) -> None:
        engine, _, view, proc = _thread()
        assert self._release(engine, view["id"], proc, event="resume")[1] == {"error": "bad_event", "message": "expected release"}

    def test_another_process_another_host_another_session_and_no_evidence_are_refused(self) -> None:
        engine, _, view, proc = _thread()
        assert _outcome(self._release(engine, view["id"], {**proc, "pid": 1})) == (409, "held")
        assert _outcome(self._release(engine, view["id"], {**proc, "host": "host-b"})) == (403, "other_host")
        assert _outcome(self._release(engine, view["id"], {**proc, "session_id": "s-other"})) == CHANGED
        assert _outcome(self._release(engine, view["id"], {"session_id": proc["session_id"]})) == (400, "missing_evidence")
        assert engine._holders[view["id"]]["state"] == "live"

    def test_an_expired_token_is_401_and_the_tenant_credential_does_not_check_whose_token_it_is(self) -> None:
        """``releaser`` is null for the tenant credential (``IdentityHandler``): a live token of another identity passes."""
        engine, clock, view, proc = _thread()
        other = engine.handle("POST", "/v1/identity", None, _process())[1]
        assert self._release(engine, view["id"], proc, token=other["identity_token"])[0] == 200
        clock.now = LIFE
        assert self._release(engine, view["id"], proc, token=view["identity_token"]) == (401, {"error": "unauthorized"})

    def test_a_release_answers_no_token_and_issues_none(self) -> None:
        """``TOKEN_EVENTS`` has no ``release``: the answer carries no ``identity_token`` and the stand-in records no issue."""
        engine, _, view, proc = _thread()
        issued = len(engine.issued)
        code, out = self._release(engine, view["id"], proc)
        assert code == 200 and "identity_token" not in out and (out["event"], out["noop"]) == ("release", False)
        assert len(engine.issued) == issued
        again = self._release(engine, view["id"], proc)
        assert again[0] == 200 and again[1]["noop"] is True and "identity_token" not in again[1]

    def test_the_same_process_is_host_pid_and_started_at_without_proc_start(self) -> None:
        """``releaseEphemeral`` and ``acquire`` compare with ``sameProcess``, which has no proc_start."""
        engine, _, view, proc = _thread()
        restamped = {**proc, "proc_start": "2026-12-24T11:11:11Z"}
        code, resumed = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None,
                                      {"event": "resume", "expected_generation": 1, **restamped})
        assert code == 200 and resumed["generation"] == 1
        code, out = self._release(engine, view["id"], {**restamped, "proc_start": "2026-12-24T12:12:12Z"})
        assert code == 200 and out["state"] == "unheld"


class TestDataCredentialRelease:
    """``IdentityFence.requireCaller`` before the bind, for a data credential's ``release`` on either route."""

    def _data_thread(self) -> tuple[engine_mod.StubIdentityEngine, dict[str, Any], dict[str, Any]]:
        engine = engine_mod.StubIdentityEngine(life_s=LIFE, clock=FakeClock(), data_credential=True)
        proc = _process()
        view = engine.handle("POST", "/v1/identity", None, {"kind": "thread_initial", "bind": proc})[1]
        return engine, view, proc

    @pytest.mark.parametrize("route", ["release-thread", "bind"])
    def test_the_holders_own_token_releases_it(self, route: str) -> None:
        engine, view, proc = self._data_thread()
        code, out = _thread_bind(engine, view["id"], {"event": "release", "expected_generation": 1, **proc},
                                 token=view["identity_token"], route=route)
        assert code == 200 and out["state"] == "unheld"

    def test_no_token_is_403_identity_token_required(self) -> None:
        engine, view, proc = self._data_thread()
        assert _outcome(_thread_bind(engine, view["id"], {"event": "release", "expected_generation": 1, **proc},
                                     route="release-thread")) == (403, "identity_token_required")

    def test_a_superseded_token_is_409_generation_superseded(self) -> None:
        engine, view, proc = self._data_thread()
        engine.supersede(view["id"])
        assert _outcome(_thread_bind(engine, view["id"], {"event": "release", "expected_generation": 2, **proc},
                                     token=view["identity_token"], route="release-thread")) == (409, "generation_superseded")

    def test_a_token_whose_identity_is_not_held_is_409_identity_not_held(self) -> None:
        engine, view, proc = self._data_thread()
        engine.release_identity(view["id"])
        assert _outcome(_thread_bind(engine, view["id"], {"event": "release", "expected_generation": 1, **proc},
                                     token=view["identity_token"], route="release-thread")) == (409, "identity_not_held")

    def test_a_token_naming_another_identity_is_403_not_owner(self) -> None:
        engine, view, proc = self._data_thread()
        other = engine.handle("POST", "/v1/identity", None, _process())[1]
        assert _outcome(_thread_bind(engine, view["id"], {"event": "release", "expected_generation": 1, **proc},
                                     token=other["identity_token"], route="release-thread")) == (403, "not_owner")


class TestEnd:
    def test_an_end_answers_no_token_and_an_end_of_an_ended_identity_is_a_no_op(self) -> None:
        """``end`` returns early on an ended identity (noop) and, like ``release``, is not in ``TOKEN_EVENTS``."""
        engine, _, view, proc = _thread()
        issued = len(engine.issued)
        body = {"event": "end", "expected_generation": 1, **proc}
        code, out = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, body)
        assert code == 200 and out["state"] == "ended" and out["noop"] is False and "identity_token" not in out
        code, again = engine.handle("POST", f"/v1/identity/{view['id']}/bind", None, body)
        assert code == 200 and again["state"] == "ended" and again["noop"] is True
        assert len(engine.issued) == issued

def test_the_hook_route_classifier_counts_a_thread_bind_as_a_bind() -> None:
    assert reqs.hook_route("/v1/identity/i101/bind-ephemeral-thread") == "bind"
    assert reqs.hook_route("/v1/identity/i101/bind") == "bind"
