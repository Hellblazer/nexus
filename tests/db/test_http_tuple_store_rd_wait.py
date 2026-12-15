# SPDX-License-Identifier: AGPL-3.0-or-later
"""A blocking ascending ``rd`` is sent to the engine as ``/v1/tuples/wait``.

The edge gives its long-poll admission class only to the exact path ``/v1/tuples/wait``; a
blocking ``/v1/tuples/rd`` took the 16-permit main pool for up to 25 s. A ``/wait`` whose spec
carries no ``announce`` returns what ``rd`` returns (same query, same cursor, same park slot),
so ``HttpTupleStore.rd`` with ``timeout_s > 0`` and ``order="asc"`` rides ``/wait``. A read that
``/wait`` cannot express stays on ``/rd``: ``timeout_s=0``, every descending read, and a payload
with a key the spec does not carry.

Two tests run against the engine substrate (one tenant each). A request recorder on the store's
``httpx`` client (an event hook) says which path went out. A row is written mid-park by watching
the engine's own ``park_stats`` gauge: the park slot is taken after the first query came back
empty, so a write made once the gauge has risen lands inside the park, with no sleep standing in
for that state. The classes at the end stub the transport.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from nexus import ci_wait
from nexus.db.t2 import http_tuple_store
from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin
from nexus.db.t2.http_tuple_store import (
    BoardReadParkCapError,
    HttpTupleStore,
    ParkCapExceededError,
    UnknownSubspaceError,
)
from nexus.db.t2.records import TupleRow
from tests._settle import settle

_RD = "/v1/tuples/rd"
_WAIT = "/v1/tuples/wait"
#: A hang bound for the park observations below, not a performance assertion.
_HANG_S = 60.0
#: How long a test's blocking read may park; the row it waits for arrives at once.
_PARK_S = 20
SUBSPACE = "session/state"


def _uniq(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _recording(store: HttpTupleStore) -> list[str]:
    """Paths of every request *store* sends from now on, in order."""
    paths: list[str] = []
    store._client.event_hooks["request"].append(lambda request: paths.append(request.url.path))
    return paths


def _drain(wire: list[str]) -> list[str]:
    """The paths recorded so far; the list starts empty again."""
    seen = list(wire)
    wire.clear()
    return seen


def _post_row(store: HttpTupleStore, session: str, body: str) -> TupleRow:
    store.out(SUBSPACE, {"session": session}, body=body, nonce=_uniq("n"))
    rows = store.rd(SUBSPACE, {"session": session}, n=300)
    return next(r for r in rows if r.body == body)


class _Parked:
    """A call running on its own thread, and the means to write once it is parked."""

    def __init__(self, observer: HttpTupleStore, call: Callable[[], Any]) -> None:
        self._observer = observer
        # No ordering closes this window: the gauge is engine-wide. A stray park released after this read leaves the gauge
        # never above the baseline, and await_park times out (a failure). A stray park that starts before the call lifts the
        # gauge above the baseline early, so the write can land before the call's first query and the test passes without
        # having proved a mid-park write.
        self._baseline = observer.park_stats().global_in_use
        self.result: Any = None
        self.error: BaseException | None = None

        def run() -> None:
            try:
                self.result = call()
            except BaseException as exc:  # noqa: BLE001 -- handed to the test thread, re-raised in finish()
                self.error = exc

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def await_park(self) -> None:
        """Returns once the engine's global park gauge is above its starting value: the call holds a park slot."""

        def not_parked() -> object:
            if not self._thread.is_alive():
                self.finish()  # re-raises the call's own error
                pytest.fail("the call returned without parking on the engine")
            in_use = self._observer.park_stats().global_in_use
            return in_use <= self._baseline and {"global_in_use": in_use, "baseline": self._baseline}

        settle(not_parked, _HANG_S, interval=0.02, what="the call's park")

    def finish(self) -> Any:
        self._thread.join(_HANG_S)
        assert not self._thread.is_alive(), "the parked call never returned"
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def stores(t2_service_env: str):
    reader, writer = HttpTupleStore(), HttpTupleStore()
    try:
        yield reader, writer
    finally:
        reader.close()
        writer.close()


class TestBlockingAscendingReadRidesWait:
    def test_a_row_written_mid_park_is_returned_and_find_done_row_parks_as_a_wait(self, stores) -> None:
        reader, writer = stores
        session = _uniq("park")
        wire = _recording(reader)
        parked = _Parked(writer, lambda: reader.rd(SUBSPACE, {"session": session}, n=5, timeout_s=_PARK_S))
        parked.await_park()
        writer.out(SUBSPACE, {"session": session}, body="arrived", nonce=_uniq("n"))
        rows = parked.finish()
        assert [r.body for r in rows] == ["arrived"]
        assert rows[0].keys == {"session": session} and rows[0].subspace == SUBSPACE
        assert _drain(wire) == [_WAIT]

        sha = uuid.uuid4().hex + uuid.uuid4().hex[:8]
        subspace = ci_wait.done_subspace("nexus", "develop")
        topic = subspace.removeprefix("board/ci/")
        parked = _Parked(
            writer,
            lambda: ci_wait.find_done_row(reader, subspace, sha, timeout_s=_PARK_S + 5, park_s=_PARK_S),
        )
        parked.await_park()
        body = json.dumps({"state": "concluded", "sha": sha, "runs": [[7, 1, "CI", "success"]], "url": "https://example.test/run/7"})
        row_id = writer.out(
            subspace, {"topic": topic}, {"from": "test", "kind": "sha", "outcome": "success"}, body, nonce=_uniq("n"),
        )
        done = parked.finish()
        assert done is not None
        assert (done.tuple_id, done.sha, done.outcome_dim) == (row_id, sha, "success")
        assert [(r.run_id, r.conclusion) for r in done.runs] == [(7, "success")]
        assert _drain(wire) == [_RD, _WAIT], "the drain of what is already there is a probe; the park is a wait"

    def test_the_cursor_pattern_and_page_hold_an_empty_park_is_empty_and_what_a_wait_cannot_say_stays_on_rd(self, stores) -> None:
        reader, writer = stores
        mine, other = _uniq("mine"), _uniq("other")
        first = _post_row(writer, mine, "a1")
        for body in ("a2", "a3", "a4"):
            _post_row(writer, mine, body)
        _post_row(writer, other, "b1")
        wire = _recording(reader)

        after_first = reader.rd(SUBSPACE, {"session": mine}, n=2, since=(first.created_at, first.id), timeout_s=5)
        assert [r.body for r in after_first] == ["a2", "a3"], "since is exclusive, n caps the page, the pattern drops the other session"
        assert all(r.keys == {"session": mine} for r in after_first)

        tail = after_first[-1]
        rest = reader.rd(SUBSPACE, {"session": mine}, n=5, since=(tail.created_at, tail.id), timeout_s=5)
        assert [r.body for r in rest] == ["a4"]

        nothing = reader.rd(SUBSPACE, {"session": _uniq("nobody")}, n=5, timeout_s=1)
        assert nothing == [], "a park that times out with no match is an empty list, not an error"
        assert _drain(wire) == [_WAIT, _WAIT, _WAIT]

        assert [r.body for r in reader.rd(SUBSPACE, {"session": mine}, n=5)] == ["a1", "a2", "a3", "a4"]
        probe = reader.rd(SUBSPACE, {"session": _uniq("none")}, n=1, timeout_s=0)
        assert probe == []
        page = reader.rd_newest(SUBSPACE, {"session": mine}, n=1, timeout_s=5)
        assert [r.body for r in page.rows] == ["a4"], "a descending read with a timeout still returns the newest row"
        descending = reader.rd(SUBSPACE, {"session": mine}, n=1, timeout_s=5, order="desc")
        assert [r.body for r in descending] == ["a4"]
        assert _drain(wire) == [_RD] * 4, "timeout 0 and every descending read are /rd"

        missing = _uniq("nosuch") + "/space"
        with pytest.raises(UnknownSubspaceError) as via_rd:
            reader.rd(missing, n=1)
        with pytest.raises(UnknownSubspaceError) as via_wait:
            reader.rd(missing, n=1, timeout_s=5)
        assert _drain(wire) == [_RD, _WAIT]
        assert str(via_wait.value) == str(via_rd.value)


def _wire_row(body: str) -> dict[str, Any]:
    return {
        "id": "ab" * 32, "subspace": SUBSPACE, "template": "session/state", "keys": {"session": "s"}, "dims": {},
        "body": body, "claim_state": None, "claimant": None, "created_at": "2026-12-13T10:00:00Z",
    }


def _stubbed(monkeypatch: pytest.MonkeyPatch, respond: Callable[[str], dict[str, Any]]) -> tuple[HttpTupleStore, list[tuple[str, dict, dict]]]:
    """A store whose ``_post`` records ``(path, payload, kwargs)`` and answers with ``respond(path)``; no engine."""
    calls: list[tuple[str, dict, dict]] = []

    def _post(self, path, payload, **kwargs):
        calls.append((path, payload, kwargs))
        return respond(path)

    monkeypatch.setattr(HttpTupleStore, "_post", _post)
    return HttpTupleStore.__new__(HttpTupleStore), calls


class TestTheWaitRequest:
    def test_the_body_is_one_spec_with_the_rd_fields_and_the_park_margin_on_the_http_timeout(self, monkeypatch) -> None:
        store, calls = _stubbed(monkeypatch, lambda p: {"results": [{"subspace": SUBSPACE, "tuples": [_wire_row("m1")]}]})
        rows = store.rd(SUBSPACE, {"session": "s"}, n=3, since=("2026-12-13T09:00:00Z", "cd" * 32), timeout_s=7)
        assert [r.body for r in rows] == ["m1"]
        (path, payload, kwargs), = calls
        assert path == "/wait" and kwargs == {"mutates": False, "timeout": 7 + http_tuple_store._PARK_TIMEOUT_MARGIN_S}
        assert payload == {
            "subspaces": [{
                "subspace": SUBSPACE, "n": 3, "keys_pattern": {"session": "s"},
                "since": {"created_at": "2026-12-13T09:00:00Z", "id": "cd" * 32},
            }],
            "timeout_s": 7,
        }

    def test_an_unset_pattern_and_cursor_are_left_off_the_spec(self, monkeypatch) -> None:
        store, calls = _stubbed(monkeypatch, lambda p: {"results": []})
        assert store.rd(SUBSPACE, timeout_s=2) == []
        assert calls[0][1] == {"subspaces": [{"subspace": SUBSPACE, "n": 1}], "timeout_s": 2}

    def test_a_request_the_wait_wrapper_pushes_past_the_cap_goes_to_rd_and_is_answered(self, monkeypatch) -> None:
        pattern: dict[str, str] = {}
        while True:
            size = len(json.dumps(
                {"subspace": SUBSPACE, "n": 1, "keys_pattern": pattern, "timeout_s": 5}, ensure_ascii=False, separators=(",", ":"),
            ))
            room = http_tuple_store._MAX_REQUEST_BODY_BYTES - size
            if room < 260:
                break
            pattern[f"k{len(pattern):03d}"] = "x" * 200
        pattern["pad"] = "y" * (room - len(',"pad":""'))
        rd_size = len(json.dumps({"subspace": SUBSPACE, "n": 1, "keys_pattern": pattern, "timeout_s": 5}, ensure_ascii=False, separators=(",", ":")))
        assert rd_size == http_tuple_store._MAX_REQUEST_BODY_BYTES, "the /rd body sits exactly on the cap"
        store, calls = _stubbed(monkeypatch, lambda p: {"tuples": [_wire_row("m1")]})
        assert [r.body for r in store.rd(SUBSPACE, pattern, timeout_s=5)] == ["m1"]
        assert [c[0] for c in calls] == ["/rd"]

    def test_the_spec_carries_each_named_rd_field_and_an_rd_payload_that_grows_one_fails_here(self, monkeypatch) -> None:
        """A field added to the /rd payload must be a decision about the /wait spec, not a silent drop."""
        store, calls = _stubbed(monkeypatch, lambda p: {"results": []} if p == "/wait" else {"tuples": [], "order": "desc", "limit": 3})
        since = ("2026-12-13T09:00:00Z", "cd" * 32)
        store.rd(SUBSPACE, {"session": "s"}, n=3, since=since, timeout_s=7)
        store.rd(SUBSPACE, {"session": "s"}, n=3, since=since, timeout_s=7, order="desc")
        store.rd(SUBSPACE, {"session": "s"}, n=3, since=since)
        (wait_path, wait_body, _), (rd_path, rd_payload, _), (probe_path, probe_payload, _) = calls
        assert (wait_path, rd_path, probe_path) == ("/wait", "/rd", "/rd")
        assert set(rd_payload) == {"subspace", "n", "keys_pattern", "since", "timeout_s", "order"}
        (spec,) = wait_body["subspaces"]
        assert set(spec) == {"subspace", "n", "keys_pattern", "since"}
        assert set(spec) == set(probe_payload), "every field of the non-blocking /rd payload is on the spec"
        assert set(rd_payload) == set(spec) | {"timeout_s", "order"}, "the descending /rd payload adds only the park and the order"


    def test_a_payload_key_the_spec_lacks_sends_the_read_to_rd(self, monkeypatch) -> None:
        """A field added to the /rd payload must reach the engine, so a payload the spec cannot carry stays on /rd."""
        monkeypatch.setattr(http_tuple_store, "_add_order", lambda payload, order: payload.update(future_field=1))
        store, calls = _stubbed(monkeypatch, lambda p: {"tuples": [_wire_row("m1")]})
        assert [r.body for r in store.rd(SUBSPACE, {"session": "s"}, timeout_s=5)] == ["m1"]
        (path, payload, _), = calls
        assert path == "/rd" and payload["future_field"] == 1 and payload["timeout_s"] == 5


def _refusal(path: str, code: str) -> httpx.HTTPStatusError:
    """A 429 as the engine sends it: ``results`` on /wait, ``tuples`` on /rd."""
    empty = {"results": []} if path.endswith("/wait") else {"tuples": []}
    request = httpx.Request("POST", f"http://x.test{path}")
    response = httpx.Response(429, json={**empty, "error": code, "detail": f"{code} detail"}, request=request)
    return httpx.HTTPStatusError("HTTP 429", request=request, response=response)


class TestARefusedParkIsTheSameTypedErrorOnBothRoutes:
    @pytest.mark.parametrize("code,cls", [("ParkCapExceeded", ParkCapExceededError), ("BoardReadParkCap", BoardReadParkCapError)])
    def test_a_429_on_the_wait_raises_what_a_429_on_rd_raises(self, monkeypatch, code: str, cls: type[Exception]) -> None:
        sent: list[str] = []

        def refuse(self, path, payload, **kwargs):
            sent.append(path)
            raise _refusal(path, code)

        monkeypatch.setattr(RefreshableHttpStoreMixin, "_post", refuse)
        store = HttpTupleStore.__new__(HttpTupleStore)
        with pytest.raises(cls) as via_wait:
            store.rd(SUBSPACE, {"session": "s"}, timeout_s=5)
        with pytest.raises(cls) as via_rd:
            store.rd(SUBSPACE, {"session": "s"}, timeout_s=5, order="desc")
        assert sent == ["/v1/tuples/wait", "/v1/tuples/rd"]
        assert via_wait.value.code == via_rd.value.code == code
        assert str(via_wait.value) == str(via_rd.value)
