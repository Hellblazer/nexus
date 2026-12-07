# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35 (fix round 2): after one call has waited out the boot floor, the next ones ask ``/v1/status`` before they wait.

A note put makes four refused calls in a row, and each used to wait its own 60 s window (four minutes). Now the first call that
exhausts its retry on a ``boot_floor`` 503 records, in process, that a floor was seen; a later call that meets a floor 503 reads
``GET /v1/status`` ONCE before it enters its retry. ``held: false`` means the floor is still up and the call fails at once with the
same error; ``held: true`` clears the flag and the call proceeds as before; an unreadable status proceeds as before. The flag never
refuses a call by itself and has no timer: it only means "check status first". Both transports share it through ``gateway_backoff``.
"""
from __future__ import annotations

import io
import urllib.error

import httpx
import pytest

import nexus.db.gateway_backoff as gb
import nexus.db.http_engine_status as hes
import nexus.db.http_vector_client as hv
from nexus.db.t2 import _refreshable_client as mod
from tests._module_seam import module_time

_BODY = b'{"error":"the engine is serving migration-only","reason":"boot_floor","missing":["name_key_drop_move"]}'
_PLAIN_503 = b'{"error":"overloaded"}'


class _Engine:
    """The transports and the status read, faked: every collection call answers ``body`` with a 503 while ``serving`` is False."""

    def __init__(self, monkeypatch, tmp_path, *, status) -> None:
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        self.sleeps: list[float] = []
        self.status_reads = 0
        self.attempts: list[str] = []
        self.body = _BODY
        self.serving = False
        self.status = status   # a dict, None (unreadable) or a callable returning either
        module_time(monkeypatch, hv).sleep = self.sleeps.append
        module_time(monkeypatch, mod).sleep = self.sleeps.append
        monkeypatch.setattr(hv, "_attempt_url", lambda: _ENDPOINT)   # the vector client's endpoint of the attempt (the real one stashes it)
        monkeypatch.setattr(hv, "_request_once", self._vector)
        monkeypatch.setattr(mod.RefreshableHttpStoreMixin, "_request_once", lambda store, method, path, *a, **k: self._t2(method, path))
        monkeypatch.setattr(gb, "_fetch_engine_status", self._fetch_status)
        gb.reset_boot_floor_seen()

    def _fetch_status(self):
        self.status_reads += 1
        return self.status() if callable(self.status) else self.status

    def _vector(self, method, path, **_k):
        self.attempts.append(f"vector {method} {path}")
        if self.serving or not gb.is_boot_floor_refused_path(path):
            return {"ok": True}
        raise urllib.error.HTTPError(url="http://svc" + path, code=503, msg="err", hdrs={"Retry-After": "5"}, fp=io.BytesIO(self.body))

    def _t2(self, method, path):
        self.attempts.append(f"t2 {method} {path}")
        if self.serving or not gb.is_boot_floor_refused_path(path):
            return {"ok": True}
        request = httpx.Request(method, "http://svc" + path)
        raise httpx.HTTPStatusError(
            "503", request=request, response=httpx.Response(503, headers={"Retry-After": "5"}, content=self.body, request=request))

    def t3(self):
        return hv._request("GET", "/v1/vectors/stats", tenant="default", timeout=5, body=None)

    def t2call(self, path="/v1/catalog/collections/get", *, base_url=None):
        store = mod.RefreshableHttpStoreMixin(base_url=base_url or _ENDPOINT, _token="t")
        return store._once_with_gateway_retry("GET", path)


_ENDPOINT = "http://127.0.0.1:9"
_HELD_FALSE = {"boot_floor": {"held": False, "missing": ["name_key_drop_move"]}}
_HELD_TRUE = {"boot_floor": {"held": True, "missing": []}}


def test_the_second_call_under_a_held_floor_fails_at_once_after_one_status_read(monkeypatch, tmp_path) -> None:
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    first_wait = sum(eng.sleeps)
    assert 55.0 <= first_wait <= 65.0 and eng.status_reads == 0, "the first call waits its window; nothing says a floor was seen yet"
    n = len(eng.attempts)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        eng.t2call()
    assert eng.status_reads == 1 and sum(eng.sleeps) == first_wait, "one status read and no second window"
    assert len(eng.attempts) == n + 1, "the call went out once and was refused; no retry"
    assert caught.value.response.status_code == 503, "the same error reaches the boundary, which words it"
    assert caught.value.response.json()["missing"] == ["name_key_drop_move"], "the call's own 503, not one built from the status body"
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    assert eng.status_reads == 2 and sum(eng.sleeps) == first_wait, "each later call reads status once and waits no more"


def test_a_floor_that_lifts_is_not_remembered_against_the_next_call(monkeypatch, tmp_path) -> None:
    """An MCP server lives for days: a floor seen once must not refuse a call after the floor has lifted."""
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    assert gb.boot_floor_seen(_ENDPOINT)
    eng.serving, eng.status = True, _HELD_TRUE   # the floor lifts
    n_sleeps = len(eng.sleeps)
    assert eng.t3() == {"ok": True}, "the next call succeeds with no restart"
    assert eng.t2call() == {"ok": True}
    assert len(eng.sleeps) == n_sleeps, "and no extra wait"
    # A later floor (the engine restarts) meets a client that remembers nothing: it waits for that floor as it always did.
    assert not gb.boot_floor_seen(_ENDPOINT), "a success is the floor lifting: nothing survives it"
    eng.serving, eng.status = False, _HELD_FALSE
    before = sum(eng.sleeps)
    with pytest.raises(httpx.HTTPStatusError):
        eng.t2call()
    assert 55.0 <= sum(eng.sleeps) - before <= 65.0 and eng.status_reads == 0, "a new floor gets its own window"


def test_a_status_that_says_the_floor_has_lifted_clears_the_flag_and_the_call_goes_on_as_before(monkeypatch, tmp_path) -> None:
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    # The next call meets a 503 floor body (a stale one, or a replica), but status now says held: it retries for its window.
    eng.status = _HELD_TRUE
    before = sum(eng.sleeps)
    with pytest.raises(httpx.HTTPStatusError):
        eng.t2call()
    assert eng.status_reads == 1 and 55.0 <= sum(eng.sleeps) - before <= 65.0, "held=true: it proceeds exactly as today"
    assert gb.boot_floor_seen(_ENDPOINT), "it exhausted its own retry on a floor 503, so a floor was seen again"


@pytest.mark.parametrize(
    "unreadable",
    [None, {}, {"boot_floor": "garbage"}, {"boot_floor": {"missing": ["x"]}}, {"boot_floor": {"held": False}}, {"boot_floor": {"held": False, "missing": "x"}}, {"boot_floor": {"held": "no", "missing": []}}],
    ids=["none", "empty", "garbage", "no-held", "no-missing-list", "missing-not-a-list", "held-not-a-bool"],
)
def test_an_unreadable_status_never_fails_a_call_fast(monkeypatch, tmp_path, unreadable) -> None:
    eng = _Engine(monkeypatch, tmp_path, status=None)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    eng.status = unreadable
    before = sum(eng.sleeps)
    with pytest.raises(httpx.HTTPStatusError):
        eng.t2call()
    assert eng.status_reads == 1
    assert 55.0 <= sum(eng.sleeps) - before <= 65.0, "the call waits its window as today"


def test_a_status_read_that_raises_is_unreadable(monkeypatch, tmp_path) -> None:
    def boom():
        raise RuntimeError("endpoint unresolvable")

    eng = _Engine(monkeypatch, tmp_path, status=boom)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    before = sum(eng.sleeps)
    with pytest.raises(httpx.HTTPStatusError):
        eng.t2call()
    assert 55.0 <= sum(eng.sleeps) - before <= 65.0


def test_a_503_that_is_not_the_floor_never_sets_the_flag(monkeypatch, tmp_path) -> None:
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    eng.body = _PLAIN_503
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    with pytest.raises(httpx.HTTPStatusError):
        eng.t2call()
    assert not gb.boot_floor_seen(_ENDPOINT) and eng.status_reads == 0
    per_call = len(gb._GATEWAY_RETRY_SLEEPS) + 1
    assert len(eng.attempts) == 2 * per_call, "an overloaded edge keeps its short schedule, never the floor's minute"


def test_a_permanent_floor_does_not_set_the_flag(monkeypatch, tmp_path) -> None:
    """It raises at the first answer already; nothing was waited out."""
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    eng.body = b'{"reason":"boot_floor","missing":["pg_background"]}'
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    assert not gb.boot_floor_seen(_ENDPOINT) and eng.sleeps == []


def test_the_flag_is_per_process_state_the_test_hook_clears() -> None:
    gb.note_boot_floor_exhausted(_ENDPOINT)
    assert gb.boot_floor_seen(_ENDPOINT)
    gb.reset_boot_floor_seen()
    assert not gb.boot_floor_seen(_ENDPOINT)


# ── the bar of the confirmation critique: when the status is read, and what clears the flag ──────────────────────────────


def test_a_route_the_floor_does_not_refuse_is_never_failed_by_the_flag(monkeypatch, tmp_path) -> None:
    """T2 memory, plans and tuples serve under the floor: with a floor seen, they are sent, and the status is not read first."""
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    reads, sleeps = eng.status_reads, len(eng.sleeps)
    assert eng.t2call("/v1/memory/get") == {"ok": True}
    assert eng.status_reads == reads and len(eng.sleeps) == sleeps, "no status read before sending, no wait"
    assert gb.boot_floor_seen(_ENDPOINT), "and serving a route outside the floor says nothing about the floor"


def test_a_success_on_a_refused_route_clears_the_flag_and_one_on_another_route_does_not(monkeypatch, tmp_path) -> None:
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    eng.t2call("/v1/scratch/get")
    assert gb.boot_floor_seen(_ENDPOINT)
    eng.serving = True
    eng.t2call("/v1/catalog/collections/get")
    assert not gb.boot_floor_seen(_ENDPOINT)


def test_the_flag_belongs_to_the_endpoint_that_exhausted_its_floor(monkeypatch, tmp_path) -> None:
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    with pytest.raises(urllib.error.HTTPError):
        eng.t3()
    before = sum(eng.sleeps)
    with pytest.raises(httpx.HTTPStatusError):
        eng.t2call(base_url="http://127.0.0.1:10")
    assert eng.status_reads == 0, "another endpoint's floor is not this one's"
    assert 55.0 <= sum(eng.sleeps) - before <= 65.0
    assert gb.boot_floor_seen("http://127.0.0.1:10") and gb.boot_floor_seen(_ENDPOINT)


def test_the_status_is_one_short_bounded_read(monkeypatch) -> None:
    seen: list[float] = []
    monkeypatch.setattr(hes, "fetch_engine_status", lambda *, timeout, **_k: seen.append(timeout) or None)
    gb.note_boot_floor_exhausted(_ENDPOINT)
    assert gb.boot_floor_still_held(_ENDPOINT) is False
    assert seen == [gb._FLOOR_STATUS_TIMEOUT_S] and gb._FLOOR_STATUS_TIMEOUT_S <= 5.0


def test_a_batch_that_spans_a_floor_fails_its_items_in_seconds_then_resumes_when_the_floor_lifts(monkeypatch, tmp_path) -> None:
    """A verb that loops over items (nx index repo, a backfill): the first item waits its window, the rest are refused at once while
    the floor is held, and the first item after the lift is served, with no restart and no wait."""
    eng = _Engine(monkeypatch, tmp_path, status=_HELD_FALSE)
    outcomes: list[str] = []
    for item in range(8):
        if item == 5:
            eng.serving, eng.status = True, _HELD_TRUE   # the floor lifts between items 4 and 5
        before = sum(eng.sleeps)
        try:
            eng.t2call() if item % 2 else eng.t3()
            outcomes.append("served")
        except (urllib.error.HTTPError, httpx.HTTPStatusError):
            outcomes.append("refused-after-wait" if sum(eng.sleeps) - before >= 55.0 else "refused-at-once")
    assert outcomes == ["refused-after-wait", "refused-at-once", "refused-at-once", "refused-at-once", "refused-at-once", "served", "served", "served"]
    assert sum(eng.sleeps) <= 65.0, "one window for the whole batch, however many items met the floor"
