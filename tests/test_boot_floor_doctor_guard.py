# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35: ``nx doctor`` under a closed boot floor finishes in seconds and names the floor.

While the engine is serving migration-only every collection route answers 503 ``boot_floor``, and each doctor check that calls one used to
wait its own 60 s window (about 900 s in all, measured on a 215,000-chunk store). The doctor reads ``/v1/status`` first. When that says the
floor is up (``boot_floor.held`` false, with a ``missing`` list), it marks the engine's endpoint as a floor seen, so the first collection
call of every check reads ``/v1/status`` once and fails at once instead of waiting. The floor row, built from the same status, says what the
engine waits for. The transports are faked as in ``test_boot_floor_fail_fast.py``; no engine runs.
"""
from __future__ import annotations

import httpx
import pytest
from click.testing import CliRunner

import nexus.db.gateway_backoff as gb
import nexus.db.http_engine_status as hes
import nexus.db.service_endpoint as se
from nexus.cli import main
from nexus.rdr229_completion_health import check_rdr229_completion
from tests.test_boot_floor_fail_fast import _ENDPOINT, _HELD_FALSE, _HELD_TRUE, _Engine

_FLOOR_UP = {"boot_floor": {"held": False, "missing": ["gate3_latch", "name_key_drop_move"]}}


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setattr(se, "resolve_service_endpoint_with_evidence_gate", lambda: (_ENDPOINT, "t"))


def test_a_status_that_says_the_floor_is_up_marks_the_endpoint(endpoint) -> None:
    assert gb.note_boot_floor_from_status(_FLOOR_UP) is True
    assert gb.boot_floor_seen(_ENDPOINT)


@pytest.mark.parametrize("missing", [["gate3_latch"], ["gate3_latch", "name_key_drop_move"], ["readiness_unreadable", "gate3_latch"]])
def test_a_floor_that_waits_on_the_stamp_window_marks_the_endpoint(endpoint, missing) -> None:
    assert gb.note_boot_floor_from_status({"boot_floor": {"held": False, "missing": missing}}) is True
    assert gb.boot_floor_seen(_ENDPOINT)


@pytest.mark.parametrize("missing", [["readiness_unreadable"], ["restart"], ["name_key_drop_move"], ["p35c_readers_absent"], ["p35b_list_missing"], ["restart", "name_key_drop_move"], []])
def test_a_floor_that_is_short_or_waits_on_a_restart_marks_nothing(endpoint, missing) -> None:
    """nexus-p2m1x.35 (critic S4): the mark is for the hours-long stamp window. A transient floor (the first readiness read, 36 s after a start)
    or one only a restart lifts is not marked, so a doctor run right after a start still waits its normal window and passes."""
    assert gb.note_boot_floor_from_status({"boot_floor": {"held": False, "missing": missing}}) is False
    assert not gb.boot_floor_seen(_ENDPOINT)


@pytest.mark.parametrize("status", [None, {}, {"boot_floor": {"held": True, "missing": []}}, {"boot_floor": {"held": False}}, {"boot_floor": "x"}, [1]])
def test_a_status_that_does_not_say_the_floor_is_up_marks_nothing(endpoint, status) -> None:
    assert gb.note_boot_floor_from_status(status) is False
    assert not gb.boot_floor_seen(_ENDPOINT)


def test_an_endpoint_that_cannot_be_resolved_marks_nothing(monkeypatch) -> None:
    def refuse():
        raise RuntimeError("no engine here")

    monkeypatch.setattr(se, "resolve_service_endpoint_with_evidence_gate", refuse)
    assert gb.note_boot_floor_from_status(_FLOOR_UP) is False


def _run_doctor(monkeypatch, tmp_path, status, *, serving=False):
    """``nx doctor --json`` with the status read and the health sweep faked; the sweep makes one vector call and one T2 call as checks do."""
    eng = _Engine(monkeypatch, tmp_path, status=status)
    eng.serving = serving
    monkeypatch.setattr(se, "resolve_service_endpoint_with_evidence_gate", lambda: (_ENDPOINT, "t"))
    monkeypatch.setattr(hes, "fetch_engine_status", lambda **_k: status)
    outcomes: list[str] = []

    def sweep(*, engine_status, **_k):
        for call in (eng.t3, eng.t2call):
            try:
                call()
                outcomes.append("served")
            except Exception as exc:  # noqa: BLE001 — a check records its own failure; the sweep goes on
                outcomes.append(type(exc).__name__)
        return list(check_rdr229_completion(engine_status)), True

    monkeypatch.setattr("nexus.health.run_health_checks", sweep)
    monkeypatch.setattr("nexus.health.format_health_for_json", lambda results, **_k: "\n".join(f"{r.label}: {r.detail}" for r in results))
    result = CliRunner().invoke(main, ["doctor", "--json"])
    return eng, outcomes, result


def test_doctor_under_a_closed_floor_waits_for_nothing_and_names_the_floor(monkeypatch, tmp_path) -> None:
    status = {"boot_floor": {"held": False, "missing": ["gate3_latch", "name_key_drop_move"]}}
    eng, outcomes, result = _run_doctor(monkeypatch, tmp_path, status)
    assert eng.sleeps == [], f"no collection call waited a window: {eng.sleeps}"
    assert outcomes == ["HTTPError", "HTTPStatusError"], "both calls were refused, at once, with their own 503"
    assert eng.status_reads == 2, "each call read the status once before it would have waited"
    assert "migration-only" in result.output and "collection routes answer 503 boot_floor" in result.output, result.output
    flat = " ".join(result.output.split())
    assert "has not finished moving collections to ids" in flat and "name-key drop move" in flat, "the floor row says in words what the engine waits for"
    assert "gate3_latch" not in flat and "hours" in flat, flat


def test_doctor_with_no_floor_changes_nothing(monkeypatch, tmp_path) -> None:
    eng, outcomes, _result = _run_doctor(monkeypatch, tmp_path, _HELD_TRUE, serving=True)
    assert not gb.boot_floor_seen(_ENDPOINT)
    assert eng.status_reads == 0, "a held floor never reads the status before a call"
    assert eng.sleeps == [] and outcomes == ["served", "served"], "a lifted floor serves both calls as before"


def test_without_the_guard_each_call_would_wait_its_window(monkeypatch, tmp_path) -> None:
    """The red this fixes: the same fake engine, no mark."""
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    with pytest.raises(Exception):  # noqa: B017 — the transport's own error type is not under test
        eng.t3()
    assert 55.0 <= sum(eng.sleeps) <= 65.0, "an unmarked first call waits its whole window"


def test_doctor_under_a_transient_floor_still_waits_its_window(monkeypatch, tmp_path) -> None:
    """The first-readiness floor lifts within a minute: the doctor does not mark it, so its collection checks wait and then pass as before."""
    status = {"boot_floor": {"held": False, "missing": ["readiness_unreadable"]}}
    eng, outcomes, _result = _run_doctor(monkeypatch, tmp_path, status)
    assert eng.status_reads <= 1, "the first call, unmarked, reads nothing before it waits (the second reads once, after the first spent its window)"
    assert sum(eng.sleeps) >= 55.0, f"the first call waited its window: {eng.sleeps}"
