# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``tuples.oldest_unclaimed``: mail waiting for a recipient with no live session.

8.8.0 shakedown class 4a (T2 nexus/shakedown-2026-12-15-group-b): mailbox
subspaces of ended and lapsed Codex identities held mail nobody will drain, and
the row read it as a stuck consumer (FAIL) for ever. A mailbox whose recipient
is not ``live`` is a WARN naming the state; a ``live`` recipient that does not
drain stays the FAIL. The row never guesses: a failed identity lookup keeps the
FAIL.

Fast: the tuple store and the identity client are faked at the module they are
imported from, as ``tests/test_health_tuple_doctor_rows.py`` does for the store.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import nexus.doctor_tuple_unclaimed as mod
import nexus.health as h
from nexus.identity.bind_client import IdentityApiError, IdentityUnavailableError


class _FakeSubspace:
    def __init__(self, subspace: str, available: int, **kw) -> None:
        self.subspace = subspace
        self.available = available
        self.oldest_created_at = kw.get("oldest_created_at")
        self.dead = 0
        self.claimed = kw.get("claimed", 0)
        self.lapsed = kw.get("lapsed", 0)
        self.delayed = 0
        self.oldest_claimable_created_at = kw.get("oldest_claimable_created_at")
        self.claimable_known = kw.get("claimable_known", False)


class _FakeTupleRow:
    def __init__(self, id_: str, created_at: str | None, claim_state: str | None) -> None:
        self.id = id_
        self.created_at = created_at
        self.claim_state = claim_state


class _FakeTupleStore:
    def __init__(self, subspaces, rd_by_subspace, templates=None) -> None:
        self._subspaces = subspaces
        self._rd = rd_by_subspace
        self._templates = templates or []

    def subspace_list(self, prefix=None):
        return self._subspaces

    def registry(self):
        return {"templates": self._templates}

    def rd(self, subspace, keys_pattern, n=1, since=None, timeout_s=0):
        return self._rd.get(subspace, [])


def _fake_template(name: str) -> dict:
    return {"name": name, "take": {"enabled": True}, "lock": False}


def _run_unclaimed(monkeypatch, store) -> h.HealthResult:
    monkeypatch.setattr("nexus.db.t2.http_tuple_store.HttpTupleStore", lambda *a, **k: store, raising=False)
    return h._check_tuple_unclaimed_age()[0]


def _ago(**kw) -> str:
    return (datetime.now(UTC) - timedelta(**kw)).isoformat().replace("+00:00", "Z")


class _FakeIdentityClient:
    """Stands in for ``IdentityClient``: ``states`` maps identity to its state, an
    ``Exception`` value is raised from ``show``, a ``dict`` is the raw answer, a missing key is the engine's 404
    ``unknown_identity``."""

    instances: list["_FakeIdentityClient"] = []
    from_config_exc: Exception | None = None
    from_config_calls = 0
    states: dict[str, object] = {}

    def __init__(self) -> None:
        self.shown: list[str] = []
        self.closed = False
        type(self).instances.append(self)

    @classmethod
    def from_config(cls, *, timeout: float = 10.0) -> "_FakeIdentityClient":
        cls.from_config_calls += 1
        if cls.from_config_exc is not None:
            raise cls.from_config_exc
        return cls()

    def show(self, identity: str) -> dict:
        self.shown.append(identity)
        value = type(self).states.get(identity)
        if value is None:
            raise IdentityApiError(404, "unknown_identity", "no such identity")
        if isinstance(value, Exception):
            raise value
        if isinstance(value, dict):
            return value  # a raw answer, for a body without a state
        return {"state": value}

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def identities(monkeypatch):
    """Install the fake identity client; the test sets ``identities.states``."""
    _FakeIdentityClient.instances = []
    _FakeIdentityClient.from_config_exc = None
    _FakeIdentityClient.from_config_calls = 0
    _FakeIdentityClient.states = {}
    monkeypatch.setattr("nexus.identity.bind_client.IdentityClient", _FakeIdentityClient)
    return _FakeIdentityClient


def _mailbox_store(*subspaces: str, age: dict | None = None) -> _FakeTupleStore:
    created = _ago(**(age or {"hours": 3}))
    return _FakeTupleStore(
        subspaces=[_FakeSubspace(s, available=1) for s in subspaces],
        rd_by_subspace={s: [_FakeTupleRow(f"{s[-4:]}deadbeef" * 4, created, None)] for s in subspaces},
    )


@pytest.mark.parametrize("state", ["ended", "lapsed", "unheld"])
def test_a_recipient_with_no_live_session_is_a_warn_naming_its_state(monkeypatch, identities, state) -> None:
    identities.states = {"i401": state}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401", age={"days": 3}))
    assert r.ok is False and r.warn is True
    assert f"mailbox/i401 ({state}, oldest mail 72.0h)" in r.detail
    assert "no live session" in r.detail
    (fix,) = r.fix_suggestions
    assert "seven days" in fix and "sweep deletes it" in fix and "nx tuple rd <subspace>" in fix
    assert "resend" in fix
    assert identities.instances[0].shown == ["i401"]
    assert identities.instances[0].closed is True


def test_an_unknown_recipient_404_is_a_warn(monkeypatch, identities) -> None:
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i999"))
    assert r.ok is False and r.warn is True
    assert "mailbox/i999 (unknown, " in r.detail


def test_a_live_recipient_that_does_not_drain_stays_a_fail(monkeypatch, identities) -> None:
    identities.states = {"i461": "live"}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i461", age={"hours": 12}))
    assert r.ok is False and r.warn is not True
    assert "mailbox/i461" in r.detail
    assert "no live session" not in r.detail


@pytest.mark.parametrize(
    "failure",
    [
        IdentityApiError(500, "internal", "boom"),
        IdentityApiError(404, "not_found", "no such route"),
        IdentityApiError(404, None, "proxy"),
        IdentityUnavailableError("no endpoint"),
        ConnectionError("refused"),
    ],
)
def test_a_failed_lookup_keeps_the_fail_and_says_so(monkeypatch, identities, failure) -> None:
    identities.states = {"i401": failure}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401"))
    assert r.ok is False and r.warn is not True
    assert "mailbox/i401 (3.0h old, id=" in r.detail
    assert "recipient state unavailable" in r.detail


@pytest.mark.parametrize("state", ["archived", "", 7, None])
def test_a_state_outside_the_closed_set_keeps_the_fail(monkeypatch, identities, state) -> None:
    identities.states = {"i401": {"state": state}}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401"))
    assert r.ok is False and r.warn is not True
    assert "recipient state unavailable" in r.detail


def test_an_answer_with_no_state_keeps_the_fail(monkeypatch, identities) -> None:
    identities.states = {"i401": {}}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401"))
    assert r.ok is False and r.warn is not True


def test_a_live_recipient_entry_does_not_claim_the_state_is_unavailable(monkeypatch, identities) -> None:
    identities.states = {"i461": "live"}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i461"))
    assert "recipient state unavailable" not in r.detail


def test_a_non_answer_ends_the_lookups_of_the_run(monkeypatch, identities) -> None:
    identities.states = {"i401": IdentityUnavailableError("no endpoint"), "i407": "ended"}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401", "mailbox/i407"))
    assert r.ok is False and r.warn is not True
    assert "mailbox/i401" in r.detail and "mailbox/i407" in r.detail
    assert "no live session" not in r.detail
    assert identities.instances[0].shown == ["i401"], "the second lookup never ran"
    assert identities.instances[0].closed is True


def test_a_client_that_cannot_be_built_is_tried_once(monkeypatch, identities) -> None:
    identities.from_config_exc = IdentityUnavailableError("no endpoint")
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401", "mailbox/i407"))
    assert r.ok is False and r.warn is not True
    assert identities.from_config_calls == 1


def test_live_and_ended_together_fail_and_list_both(monkeypatch, identities) -> None:
    identities.states = {"i461": "live", "i401": "ended"}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i461", "mailbox/i401", age={"hours": 12}))
    assert r.ok is False and r.warn is not True
    assert "mailbox/i461" in r.detail
    assert "mailbox/i401 (ended, " in r.detail
    assert len(identities.instances) == 1, "one client per doctor run"


def test_ended_recipient_and_a_draining_queue_are_one_warn_listing_both(monkeypatch, identities) -> None:
    identities.states = {"i401": "ended"}
    old = _ago(hours=5)
    store = _FakeTupleStore(
        subspaces=[
            _FakeSubspace("mailbox/i401", available=1),
            _FakeSubspace(
                "aspects", available=3, claimed=2, lapsed=0,
                oldest_claimable_created_at=old, claimable_known=True,
            ),
        ],
        rd_by_subspace={"mailbox/i401": [_FakeTupleRow("a" * 64, old, None)]},
        templates=[_fake_template("aspects")],
    )
    r = _run_unclaimed(monkeypatch, store)
    assert r.ok is False and r.warn is True
    assert "mailbox/i401 (ended, " in r.detail
    assert "draining" in r.detail and "aspects" in r.detail


def test_a_stale_row_from_a_failed_lookup_also_lists_the_no_live_recipient(monkeypatch, identities) -> None:
    identities.states = {"i461": IdentityApiError(500, "internal", "boom"), "i401": "ended"}
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401", "mailbox/i461"))
    assert r.ok is False and r.warn is not True
    assert "mailbox/i461" in r.detail and "mailbox/i401 (ended, " in r.detail


def test_a_non_mailbox_stale_subspace_never_looks_up_an_identity(monkeypatch, identities) -> None:
    store = _mailbox_store("queue/work", "mailbox/a", "mailbox/i401x", "mailbox/i401/sub")
    r = _run_unclaimed(monkeypatch, store)
    assert r.ok is False and r.warn is not True
    assert identities.instances == [], "no stale mailbox/i<digits> subspace, so no client"


def test_a_fresh_mailbox_does_no_lookup(monkeypatch, identities) -> None:
    r = _run_unclaimed(monkeypatch, _mailbox_store("mailbox/i401", age={"minutes": 5}))
    assert r.ok is True
    assert identities.instances == []


def test_the_check_still_comes_from_health() -> None:
    assert h._check_tuple_unclaimed_age is mod._check_tuple_unclaimed_age
