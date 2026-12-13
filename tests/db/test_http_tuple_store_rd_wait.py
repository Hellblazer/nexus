# SPDX-License-Identifier: AGPL-3.0-or-later
"""A blocking ascending ``rd`` is sent to the engine as ``/v1/tuples/wait``.

The edge gives its long-poll admission class only to the exact path ``/v1/tuples/wait``; a
blocking ``/v1/tuples/rd`` took the 16-permit main pool for up to 25 s. A ``/wait`` whose spec
carries no ``announce`` returns what ``rd`` returns (same query, same cursor, same park slot), so
``HttpTupleStore.rd`` with ``timeout_s > 0`` and ``order="asc"`` rides ``/wait``. A read that
``/wait`` cannot express stays on ``/rd``: ``timeout_s=0`` and every descending read.

Real engine, no mocks. A request recorder on the store's ``httpx`` client (an event hook) says
which path went out. A row is written mid-park by watching the engine's own ``park_stats`` gauge:
the park slot is taken after the first query came back empty, so a write made once the gauge has
risen lands inside the park, with no sleep standing in for that state.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from nexus import ci_wait
from nexus.db.t2 import http_tuple_store
from nexus.db.t2.http_tuple_store import HttpTupleStore, UnknownSubspaceError
from nexus.db.t2.records import TupleRow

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


def _post_row(store: HttpTupleStore, session: str, body: str) -> TupleRow:
    store.out(SUBSPACE, {"session": session}, body=body, nonce=_uniq("n"))
    rows = store.rd(SUBSPACE, {"session": session}, n=300)
    return next(r for r in rows if r.body == body)


class _Parked:
    """A call running on its own thread, and the means to write once it is parked."""

    def __init__(self, observer: HttpTupleStore, call: Callable[[], Any]) -> None:
        self._observer = observer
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
        tick = threading.Event()
        for _ in range(int(_HANG_S / 0.02)):
            if self._observer.park_stats().global_in_use > self._baseline:
                return
            if not self._thread.is_alive():
                break  # the call ended without parking; finish() reports why
            tick.wait(0.02)
        self.finish()
        raise AssertionError("the call returned without parking on the engine")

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
    def test_a_row_written_during_the_park_is_returned_and_the_request_was_a_wait(self, stores) -> None:
        reader, writer = stores
        session = _uniq("park")
        wire = _recording(reader)
        parked = _Parked(writer, lambda: reader.rd(SUBSPACE, {"session": session}, n=5, timeout_s=_PARK_S))
        parked.await_park()
        writer.out(SUBSPACE, {"session": session}, body="arrived", nonce=_uniq("n"))
        rows = parked.finish()
        assert [r.body for r in rows] == ["arrived"]
        assert rows[0].keys == {"session": session} and rows[0].subspace == SUBSPACE
        assert wire == [_WAIT]

    def test_since_keys_pattern_and_n_are_honoured_and_an_empty_park_returns_no_rows(self, stores) -> None:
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
        assert wire == [_WAIT, _WAIT, _WAIT]

    def test_a_read_the_wait_cannot_express_stays_on_rd(self, stores) -> None:
        reader, writer = stores
        session = _uniq("stay")
        _post_row(writer, session, "old")
        newest = _post_row(writer, session, "new")
        wire = _recording(reader)

        assert [r.body for r in reader.rd(SUBSPACE, {"session": session}, n=5)] == ["old", "new"]
        probe = reader.rd(SUBSPACE, {"session": _uniq("none")}, n=1, timeout_s=0)
        assert probe == []
        page = reader.rd_newest(SUBSPACE, {"session": session}, n=1, timeout_s=5)
        assert [r.id for r in page.rows] == [newest.id], "a descending read with a timeout still returns the newest row"
        descending = reader.rd(SUBSPACE, {"session": session}, n=1, timeout_s=5, order="desc")
        assert [r.id for r in descending] == [newest.id]
        assert wire == [_RD] * 4, "timeout 0 and every descending read are /rd"

    def test_an_unknown_subspace_with_a_timeout_raises_what_rd_raises(self, stores) -> None:
        reader, _ = stores
        missing = _uniq("nosuch") + "/space"
        wire = _recording(reader)
        with pytest.raises(UnknownSubspaceError) as via_rd:
            reader.rd(missing, n=1)
        with pytest.raises(UnknownSubspaceError) as via_wait:
            reader.rd(missing, n=1, timeout_s=5)
        assert wire == [_RD, _WAIT]
        assert str(via_wait.value) == str(via_rd.value)


class TestCiWaitFindsADoneRowPostedDuringThePark:
    def test_find_done_row_returns_the_row_and_parks_as_a_wait(self, stores) -> None:
        reader, writer = stores
        sha = uuid.uuid4().hex + uuid.uuid4().hex[:8]
        subspace = ci_wait.done_subspace("nexus", "develop")
        topic = subspace.removeprefix("board/ci/")
        wire = _recording(reader)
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
        assert wire == [_RD, _WAIT], "the drain of what is already there is a probe; the park is a wait"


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
