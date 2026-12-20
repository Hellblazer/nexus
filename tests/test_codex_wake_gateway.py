# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-5movx; src/nexus/codex_wake/__init__.py
# class: U
"""Exercise an armed watcher across a gateway outage without touching Desktop."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from nexus import codex_wake as wake
from nexus.db.engine_errors.vector_errors import VectorServiceError
from nexus.identity.bind_client import IdentityApiError, IdentityClient
from nexus.identity.thread_session import thread_session_id
from tests.test_codex_wake import Harness, IDENTITY, OWNER, THREAD, census


@pytest.mark.parametrize("route", ["holder", "session"])
@pytest.mark.parametrize("status", [502, 503, 504, 401, 403, 404, 409, 500])
def test_identity_http_response_during_poll(monkeypatch: pytest.MonkeyPatch, route: str, status: int) -> None:
    h = Harness(census(0), census(1), census(1))
    sid = thread_session_id(THREAD)
    monkeypatch.setattr(wake, "this_host", lambda: "local")
    monkeypatch.setattr(wake, "os_start_time", lambda pid: OWNER.proc_start)
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        session = request.url.path == f"/v1/identity/sessions/{sid}"
        assert session or request.url.path == f"/v1/identity/{IDENTITY}"
        requests.append((h.now, session))
        if h.now == 5 and session == (route == "session"):
            return httpx.Response(status, json={"message": "sensitive gateway detail"})
        row = dict(state="live", liveness="live", generation=OWNER.generation)
        if session:
            row.update(session_id=sid, identity=IDENTITY, current_generation=OWNER.generation)
        else:
            row.update(id=IDENTITY, holder=dict(host="local", session_id=sid, pid=OWNER.pid,
                       proc_start=OWNER.proc_start, started_at=OWNER.started_at))
        return httpx.Response(200, json=row)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = IdentityClient("https://example.invalid", "fixture", http=http)

        def run() -> int:
            return h.run(once=True, idle_turn=lambda: 1, owner=lambda: wake.current_owner(client, THREAD, IDENTITY))

        if status in (502, 503, 504):
            assert run() == 1 and h.queued == [OWNER]
            assert requests[-2:] == [(7, False), (7, True)]
            assert any(str(status) in line for line in h.lines)
        else:
            with pytest.raises(IdentityApiError) as exc:
                run()
            assert exc.value.status == status and exc.value.message == "sensitive gateway detail"
            assert h.now == 5 and not h.queued
            assert any(f"identity read returned HTTP {status}" in line and "Stopping" in line for line in h.lines)
        assert "sensitive" not in repr(h.lines)


def test_backoff_caps_and_resets_after_healthy_empty_poll() -> None:
    h = Harness()
    polls = []

    def read():
        polls.append(h.now)
        if h.now in (5, 7, 12, 22, 37):
            raise IdentityApiError(502, None, "proxy")
        return OWNER

    assert h.run(seconds=40, once=True, owner=read, census=lambda: census(1 if h.now >= 37 else 0)) == 1
    assert polls == [0, 0, 5, 7, 12, 22, 32, 37, 39, 39]
    assert h.queued == [OWNER]


@pytest.mark.parametrize("stage", ["rebound", "drained", "deadline", "unchanged"])
def test_gateway_during_final_check_does_not_commit_a_stale_reservation(tmp_path: Path, stage: str) -> None:
    h = Harness()
    journal = tmp_path / "wake"
    calls = 0

    def owner():
        nonlocal calls
        calls += 1
        if calls == 6:
            assert any(tmp_path.iterdir()) and not journal.exists()
            raise IdentityApiError(502, None, "proxy")
        if calls > 6:
            assert not journal.exists()
            if stage == "rebound":
                return replace(OWNER, generation=9)
        return OWNER

    def run() -> int:
        return h.run(seconds=6 if stage == "deadline" else 10, once=True, owner=owner,
                     census=lambda: census(1 if h.now else 0, not (stage == "drained" and h.now > 5)),
                     idle_turn=lambda: 1, reservation=journal)

    if stage == "rebound":
        with pytest.raises(wake.WakeError, match="binding changed"):
            run()
    else:
        assert run() == int(stage == "unchanged")
    assert h.queued == ([OWNER] if stage == "unchanged" else [])
    assert list(tmp_path.iterdir()) == ([journal] if stage == "unchanged" else [])
    if stage == "deadline":
        assert h.now == 6


def test_single_shot_census_gateway_restarts_the_read_cycle() -> None:
    h = Harness()

    def read():
        if h.now == 5:
            httpx.Response(502, request=httpx.Request("GET", "https://example.invalid")).raise_for_status()
        return census(1 if h.now else 0)

    assert h.run(once=True, census=read) == 1
    assert h.now == 7


def test_readiness_gateway_after_arming(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(census(0), census(1), census(1))

    def gateway(*args, **kwargs):
        raise VectorServiceError("proxy", code=503)

    monkeypatch.setattr("nexus.db.http_vector_client._get", gateway)
    assert h.run(once=True, ready=lambda: wake._check_ready(Path()) if h.now == 5 else None) == 1
    assert h.now == 7


def test_enqueue_error_is_never_replayed() -> None:
    h = Harness(census(0), census(1))

    def enqueue(owner):
        h.queued.append(owner)
        raise IdentityApiError(502, None, "ambiguous")

    with pytest.raises(IdentityApiError):
        h.run(enqueue=enqueue)
    assert h.queued == [OWNER] and h.now == 5


def test_permanent_boot_floor_failure_stops_without_retry() -> None:
    h = Harness()

    def owner():
        if h.now:
            raise IdentityApiError(503, "boot_floor", "private", {"missing": ["pg_background"]})
        return OWNER

    with pytest.raises(IdentityApiError):
        h.run(owner=owner, census=lambda: census(0))
    assert h.now == 5 and not h.queued
    assert "private" not in repr(h.lines)


def test_recovery_does_not_replay_the_last_admitted_head(tmp_path: Path) -> None:
    h = Harness()

    def owner():
        if h.now == 10:
            raise IdentityApiError(502, None, "proxy")
        return OWNER

    assert h.run(seconds=55, owner=owner, census=lambda: census(1 if h.now else 0),
                 idle_turn=lambda: int(h.now), reservation=tmp_path / "wake") == 1
    assert h.queued == [OWNER]
