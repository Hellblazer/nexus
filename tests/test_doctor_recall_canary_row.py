# SPDX-License-Identifier: AGPL-3.0-or-later
"""nx doctor's "Recall canary" row (nexus-4lnn1.1.10, RDR-230 Technical Design 7).

The engine reports its recall canary under ``per_collection_indexes.this_engine.maintenance.canary`` in
``GET /v1/status`` as counts only (``green``, ``red``, ``unmeasured``, ``last_run_at``): the route is unauthenticated,
so no ``pci_`` index is named (Sam's ruling of 2026-11-06, ask ``pci-names-on-status``, option b). The per-index list is
``canary_indexes`` on the operator-only ``GET /v1/admin/chunks-leaves``; the row names that route and calls it only when
the status counts a held index (nexus-enew7), to describe that index.

The row warns on ``red`` > 0, reports the other counts informationally, is not applicable for an engine that predates the
keys, and says "could not read" for a value it cannot read: never a clean row it did not check. The bodies are the golden
fixture the engine's own test renders (``tests/fixtures/pci_status_bodies.json``), so the row reads the names the engine
writes; the cases it does not carry are the golden bodies with one key changed.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from nexus import recall_canary_health

import nexus.db.http_engine_status as http_status
import nexus.health as health
from nexus.db.t2.http_token_store import TokenAdminAuthError
from nexus.health import _check_recall_canary

_LABEL = "Recall canary"
_FETCH = "nexus.db.http_engine_status.fetch_engine_status"
_ADMIN_ROUTE = "GET /v1/admin/chunks-leaves"
_ADMIN_FETCH = "nexus.recall_canary_health._fetch_canary_indexes"

_GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "pci_status_bodies.json").read_text())["cases"]


@pytest.fixture(autouse=True)
def _no_admin_read():
    """A held row reads the operator route when it can; no test reads it for real, so the default is "no operator token"."""
    with patch(_ADMIN_FETCH, return_value=(None, "no operator token in this test")):
        yield


def _golden(name: str) -> dict:
    return {"embedding_mode": "onnx-local", "per_collection_indexes": copy.deepcopy(_GOLDEN[name])}


def _canary(status: dict) -> dict:
    return status["per_collection_indexes"]["this_engine"]["maintenance"]["canary"]


def _with_canary(**counts) -> dict:
    body = _golden("holder_with_canary")
    _canary(body).update(counts)
    return body


def _row(status):
    rows = _check_recall_canary(status)
    assert len(rows) == 1
    assert rows[0].label == _LABEL
    return rows[0]


def _is_not_applicable(r) -> bool:
    return r.ok is True and not r.warn and not r.fatal and r.detail.startswith("not applicable")


# ── not applicable ───────────────────────────────────────────────────────────


def test_an_unreachable_engine_is_not_applicable_and_green() -> None:
    assert _is_not_applicable(_row(None))


def test_a_probe_that_raises_is_not_applicable_and_green() -> None:
    with patch(_FETCH, side_effect=RuntimeError("boom")):
        (r,) = _check_recall_canary()
    assert _is_not_applicable(r)


def test_an_engine_without_the_per_collection_indexes_object_is_not_applicable() -> None:
    assert _is_not_applicable(_row({"embedding_mode": "onnx-local"}))


def test_an_engine_that_predates_the_maintenance_object_is_not_applicable() -> None:
    for name in ("holder_with_canary", "standby_with_canary_history", "never_held_lock", "holder", "off"):
        body = _golden(name)
        body["per_collection_indexes"]["this_engine"].pop("maintenance", None)
        assert _is_not_applicable(_row(body)), name


def test_an_engine_with_maintenance_but_no_canary_key_is_not_applicable() -> None:
    body = _golden("holder_with_canary")
    del body["per_collection_indexes"]["this_engine"]["maintenance"]["canary"]
    assert _is_not_applicable(_row(body))


def test_a_per_collection_indexes_object_without_this_engine_is_not_applicable() -> None:
    body = _golden("holder_with_canary")
    del body["per_collection_indexes"]["this_engine"]
    assert _is_not_applicable(_row(body))


# ── red warns; green and unmeasured are information ──────────────────────────


def test_the_golden_red_canary_warns_with_the_count_and_the_other_counts() -> None:
    r = _row(_golden("holder_with_canary"))
    assert r.ok is False and r.warn is True and not r.fatal
    assert "1 per-collection index" in r.detail and "red" in r.detail
    assert "1 green" in r.detail and "1 unmeasured" in r.detail
    assert "2026-10-20T08:01:10Z" in r.detail


def test_the_warning_points_at_the_admin_route_and_the_key_that_names_the_index() -> None:
    r = _row(_golden("holder_with_canary"))
    text = r.detail + " ".join(r.fix_suggestions)
    assert _ADMIN_ROUTE in text and "canary_indexes" in text
    assert "operator" in text
    assert "event=pci_canary" in text, "the engine log names the collection"


def test_a_standby_with_red_history_warns_too() -> None:
    # This engine's own history stays after it becomes a standby (RDR-230 Technical Design 7).
    r = _row(_golden("standby_with_canary_history"))
    assert r.warn is True and "red" in r.detail
    assert "this engine is a standby" in r.detail


def test_a_holder_with_red_does_not_say_standby() -> None:
    r = _row(_golden("holder_with_canary"))
    assert r.warn is True and "this engine's recall canary" in r.detail
    assert "standby" not in r.detail


def test_the_count_is_plural_when_more_than_one_index_is_red() -> None:
    one = _row(_with_canary(red=1)).detail
    three = _row(_with_canary(red=3)).detail
    assert "1 per-collection index " in one and "indexes" not in one.split(";")[0]
    assert "3 per-collection indexes" in three


def test_a_body_with_no_red_is_green_and_reports_the_counts() -> None:
    r = _row(_with_canary(green=4, red=0, unmeasured=1))
    assert r.ok is True and not r.warn and not r.fatal
    assert "4 green, 0 red, 1 unmeasured" in r.detail
    assert "2026-10-20T08:01:10Z" in r.detail


def test_unmeasured_alone_is_information_not_a_warning() -> None:
    r = _row(_with_canary(green=0, red=0, unmeasured=7))
    assert r.ok is True and not r.warn
    assert "7 unmeasured" in r.detail


def test_an_engine_that_never_held_the_lock_says_no_run_yet_and_stays_green() -> None:
    r = _row(_golden("never_held_lock"))
    assert r.ok is True and not r.warn
    assert "0 green, 0 red, 0 unmeasured" in r.detail and "no run yet" in r.detail


def test_the_green_row_does_not_name_the_admin_route() -> None:
    assert _ADMIN_ROUTE not in _row(_with_canary(red=0)).detail


# ── a value that cannot be read says so, and never reads clean ───────────────


_BAD_COUNTS = [None, "2", -1, True, 1.5, [1], {}]


@pytest.mark.parametrize("bad", _BAD_COUNTS, ids=repr)
def test_a_red_count_that_is_not_a_non_negative_int_could_not_be_read(bad) -> None:
    r = _row(_with_canary(red=bad))
    assert r.ok is False and r.warn is True and not r.fatal
    assert "could not read" in r.detail


@pytest.mark.parametrize("key", ["green", "unmeasured"])
@pytest.mark.parametrize("bad", _BAD_COUNTS, ids=repr)
def test_an_unreadable_other_count_with_no_red_could_not_be_read_not_green(key, bad) -> None:
    r = _row(_with_canary(red=0, **{key: bad}))
    assert r.ok is False and r.warn is True and not r.fatal
    assert "could not read" in r.detail


def test_a_red_count_still_warns_when_another_count_is_unreadable() -> None:
    r = _row(_with_canary(red=2, green="x"))
    assert r.warn is True and "2 per-collection indexes" in r.detail
    assert "? green" in r.detail


@pytest.mark.parametrize("bad", ["x", [], 3, True], ids=repr)
def test_a_canary_object_that_is_not_an_object_could_not_be_read(bad) -> None:
    body = _golden("holder_with_canary")
    body["per_collection_indexes"]["this_engine"]["maintenance"]["canary"] = bad
    r = _row(body)
    assert r.ok is False and r.warn is True and "could not read" in r.detail


@pytest.mark.parametrize("bad", ["x", [], 3, None], ids=repr)
def test_a_maintenance_object_that_is_not_an_object_could_not_be_read(bad) -> None:
    body = _golden("holder_with_canary")
    body["per_collection_indexes"]["this_engine"]["maintenance"] = bad
    r = _row(body)
    if bad is None:
        assert _is_not_applicable(r), "a null maintenance is the key absent, as for the other rows"
    else:
        assert r.ok is False and r.warn is True and "could not read" in r.detail


def test_a_per_collection_indexes_object_that_is_not_an_object_could_not_be_read() -> None:
    r = _row({"per_collection_indexes": ["x"]})
    assert r.ok is False and r.warn is True and "could not read" in r.detail


def test_a_run_time_that_is_not_a_string_is_not_shown_and_does_not_fail_the_row() -> None:
    r = _row(_with_canary(red=0, last_run_at=12345))
    assert r.ok is True and "12345" not in r.detail


# ── fixture: every case is read, only the red ones warn ──────────────────────


def test_the_golden_fixture_is_not_vacuous() -> None:
    # Every case is read: those with a canary object say so, the rest are not applicable. A fixture reduced to bodies
    # the row ignores, or a row that stopped reading them, fails here rather than passing quietly.
    seen = {name: _row(_golden(name)) for name in _GOLDEN}
    with_canary = {n for n, r in seen.items() if not _is_not_applicable(r)}
    assert with_canary == {"holder_with_canary", "standby_with_canary_history", "never_held_lock", "holder_with_held_canary"}
    assert {n for n, r in seen.items() if r.warn} == {"holder_with_canary", "standby_with_canary_history",
                                                      "holder_with_held_canary"}


# ── wiring ───────────────────────────────────────────────────────────────────


def test_a_status_passed_in_is_used_and_nothing_is_fetched() -> None:
    with patch(_FETCH, side_effect=AssertionError("must not fetch")):
        assert _row(_golden("holder_with_canary")).warn is True
        assert _is_not_applicable(_row(None))  # the caller's fetch ran and failed


def test_left_unset_the_row_fetches_the_status_once() -> None:
    calls = {"n": 0}

    def fake(**kwargs):
        calls["n"] += 1
        return _golden("holder_with_canary")

    with patch(_FETCH, fake):
        (r,) = _check_recall_canary()
    assert calls["n"] == 1 and r.warn is True


def test_the_row_never_calls_the_operator_admin_route() -> None:
    # nx doctor reads /v1/status only; the admin route needs the operator token and is named, never called.
    with patch("nexus.db.t2.http_token_store.HttpTokenStore", side_effect=AssertionError("must not call admin")):
        assert _row(_golden("holder_with_canary")).warn is True


def test_the_sweep_runs_the_row_on_the_status_it_was_handed(monkeypatch) -> None:
    """``run_health_checks`` is called for real with a canned status and every other check stepped over, so this proves
    the row is in the sweep under its ``_check_*`` name, handed the caller's status, and its warning reaches the result."""
    ran: list[str] = []

    def stepper(_progress):
        def step(name, fn):
            ran.append(name)
            return list(fn()) if name == "_check_recall_canary" else []
        return step

    monkeypatch.setattr(health, "_row_stepper", stepper)
    monkeypatch.setattr(http_status, "fetch_engine_status", lambda *a, **k: pytest.fail("the sweep fetched the status"))

    results, _local = health.run_health_checks(engine_status=_golden("holder_with_canary"))

    assert "_check_recall_canary" in ran
    assert [r.label for r in results if r.warn] == [_LABEL]


# ── nexus-enew7 step 3: a held red_unfixed is its own state, not a plain red ──
#
# The engine counts the indexes whose anchor holds red_unfixed (a remedy ran and could not lift them) as
# canary.held, a subset of red. The status carries the count only; recall, remedy and when are in canary_indexes
# on the operator route, which the row reads when it can.

_HELD_ENTRY = {
    "index": "pci_" + "a" * 24, "state": "red", "mean_recall": 0.95, "red_after_reindex": True,
    "red_unfixed": {"held": True, "remedy": "rebuild", "recall": 0.9536, "at": "2026-10-21T09:30:00Z",
                    "reason": "rebuild_exhausted m=32 ef_construction=200"},
}
_PLAIN_RED_ENTRY = {"index": "pci_" + "b" * 24, "state": "red", "mean_recall": 0.9, "red_after_reindex": False,
                    "red_unfixed": None}


def test_a_held_canary_warns_as_its_own_state_not_as_a_plain_red() -> None:
    r = _row(_golden("holder_with_held_canary"))
    assert r.ok is False and r.warn is True and not r.fatal
    assert "held" in r.detail and "could not lift" in r.detail and "remedy ran" in r.detail
    assert "1 per-collection index" in r.detail
    assert not r.detail.startswith("this engine's recall canary reads"), "that is the plain red wording"
    assert "reads 1 per-collection index red" not in r.detail


def test_a_held_canary_names_the_admin_route_when_it_could_not_read_it() -> None:
    r = _row(_golden("holder_with_held_canary"))
    text = r.detail + " ".join(r.fix_suggestions)
    assert _ADMIN_ROUTE in text and "canary_indexes" in text and "red_unfixed" in text
    assert "no operator token in this test" in text, "why the figures are not here"


def test_a_held_canary_shows_the_recall_the_remedy_and_when_from_the_admin_route() -> None:
    with patch(_ADMIN_FETCH, return_value=([_HELD_ENTRY, _PLAIN_RED_ENTRY], "")):
        r = _row(_golden("holder_with_held_canary"))
    assert r.warn is True
    assert "0.9536" in r.detail
    assert "rebuild" in r.detail
    assert "2026-10-21T09:30:00Z" in r.detail
    assert "rebuild_exhausted m=32 ef_construction=200" in r.detail
    assert "pci_" + "b" * 24 not in r.detail, "a plain red index is not shown as held"


def test_a_held_entry_without_a_recall_says_so_and_shows_the_current_mean_recall() -> None:
    entry = {**_HELD_ENTRY, "mean_recall": 0.9512, "red_unfixed": {**_HELD_ENTRY["red_unfixed"], "recall": None}}
    with patch(_ADMIN_FETCH, return_value=([entry], "")):
        r = _row(_golden("holder_with_held_canary"))
    assert "recall at hold not recorded; now 0.951" in r.detail


def test_a_held_entry_without_a_recall_or_a_current_mean_recall_says_only_that() -> None:
    entry = {**_HELD_ENTRY, "mean_recall": None, "red_unfixed": {**_HELD_ENTRY["red_unfixed"], "recall": None}}
    with patch(_ADMIN_FETCH, return_value=([entry], "")):
        r = _row(_golden("holder_with_held_canary"))
    assert "recall at hold not recorded" in r.detail and "recall at hold not recorded; now" not in r.detail


def test_a_capped_admin_list_says_how_many_held_indexes_it_shows() -> None:
    body = _with_canary(green=0, red=3, unmeasured=0, held=3)
    with patch(_ADMIN_FETCH, return_value=([_HELD_ENTRY], "")):
        r = _row(body)
    assert "1 of 3 held indexes shown" in r.detail and "64" not in r.detail
    with patch(_ADMIN_FETCH, return_value=([_HELD_ENTRY], "")):
        assert "shown" not in _row(_golden("holder_with_held_canary")).detail, "one held, one shown: nothing is missing"


_ROLLED_BACK = {**_HELD_ENTRY, "red_unfixed": {**_HELD_ENTRY["red_unfixed"], "reason": "rebuild_unused_rolled_back"}}
_BASE_LIFT = "a green canary run, a rebuild of the index or 10% growth of the collection"


def _fixes(entries, body=None) -> str:
    with patch(_ADMIN_FETCH, return_value=(entries, "") if entries is not None else (None, "no token")):
        return " ".join((_row(body or _golden("holder_with_held_canary"))).fix_suggestions)


def test_the_lift_text_says_what_the_red_canary_reindex_skips_not_what_the_engine_rebuilds() -> None:
    text = _fixes([_HELD_ENTRY])
    assert "red-canary REINDEX skips" in text
    assert "not rebuilt again by the engine" not in text


def test_a_hold_with_an_ordinary_reason_is_also_lifted_by_a_red_query_it_does_not_list() -> None:
    text = _fixes([_HELD_ENTRY])
    assert _BASE_LIFT in text and "a red query the hold does not list" in text
    assert "rebuild_unused_rolled_back" not in text
    assert "naming a pair" not in text, "an ordinary hold has no pair to go stale"


def test_a_rolled_back_hold_is_not_lifted_by_a_new_red_query_and_the_text_says_so() -> None:
    text = _fixes([_ROLLED_BACK])
    assert _BASE_LIFT in text
    assert "a red query the hold does not list lifts" not in text and "or a red query" not in text
    assert "a new red query does not lift" in text and "rebuild_unused_rolled_back" in text
    assert "naming a pair other than the one the remedy would now try is retried once" in text


def test_mixed_holds_name_the_rolled_back_ones_as_the_exception() -> None:
    body = _with_canary(green=0, red=2, unmeasured=0, held=2)
    other = {**_HELD_ENTRY, "index": "pci_" + "c" * 24}
    text = _fixes([_HELD_ENTRY, {**_ROLLED_BACK, "index": other["index"]}], body)
    assert "a red query the hold does not list" in text and "except" in text and other["index"] in text
    assert "naming a pair other than the one the remedy would now try is retried once" in text


def test_without_the_reasons_the_text_does_not_claim_one_set_of_conditions_for_every_hold() -> None:
    text = _fixes(None)
    assert _BASE_LIFT in text and "most holds also lift on a red query the hold does not list" in text
    assert "rebuild_unused_rolled_back" in text
    assert "naming a pair other than the one the remedy would now try is retried once" in text


def test_a_partial_listing_does_not_claim_the_conditions_of_the_holds_it_did_not_show() -> None:
    body = _with_canary(green=0, red=3, unmeasured=0, held=3)
    text = _fixes([_ROLLED_BACK], body)
    assert "most holds also lift on a red query the hold does not list" in text


def test_a_listing_with_no_held_index_says_they_were_lifted_not_that_a_token_is_missing() -> None:
    with patch(_ADMIN_FETCH, return_value=([_PLAIN_RED_ENTRY], "")):
        r = _row(_golden("holder_with_held_canary"))
    text = r.detail + " " + " ".join(r.fix_suggestions)
    assert "0 of 1 held index shown" in r.detail
    assert "not in the listing" in text and "lifted since the status read" in text
    assert "needs the operator (root) token" not in text


def test_a_listing_that_could_not_be_read_still_says_the_token_is_needed() -> None:
    text = _fixes(None)
    assert "needs the operator (root) token" in text and "no token" in text


# ── the operator-route read: it never raises, and it is quick ──

_REAL_FETCH = recall_canary_health._fetch_canary_indexes
_STORE = "nexus.db.t2.http_token_store.HttpTokenStore"


def _store_returning(result=None, *, raises: Exception | None = None) -> MagicMock:
    store = MagicMock()
    store.__enter__.return_value = store
    if raises is not None:
        store.chunks_leaves.side_effect = raises
    else:
        store.chunks_leaves.return_value = result
    return MagicMock(return_value=store)


def _auth_error(status: int):
    request = httpx.Request("GET", "http://engine/v1/admin/chunks-leaves")
    return TokenAdminAuthError(["refused"], request=request, response=httpx.Response(status, request=request))


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_credential_returns_the_reason_and_no_entries(status) -> None:
    with patch(_STORE, _store_returning(raises=_auth_error(status))):
        entries, why = _REAL_FETCH()
    assert entries is None and str(status) in why and "operator (root) token" in why


def test_an_engine_without_the_route_returns_the_reason_and_no_entries() -> None:
    with patch(_STORE, _store_returning(None)):
        entries, why = _REAL_FETCH()
    assert entries is None and "404" in why


@pytest.mark.parametrize("body", [{"canary_indexes": "x"}, {"leaves": []}, ["x"], 5], ids=repr)
def test_a_body_without_a_canary_indexes_list_returns_the_reason_and_no_entries(body) -> None:
    with patch(_STORE, _store_returning(body)):
        entries, why = _REAL_FETCH()
    assert entries is None and "canary_indexes" in why


def test_a_good_body_returns_its_entries() -> None:
    with patch(_STORE, _store_returning({"canary_indexes": [_HELD_ENTRY]})):
        assert _REAL_FETCH() == ([_HELD_ENTRY], "")


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), OSError("down"),
                                   ValueError("not json")], ids=lambda e: type(e).__name__)
def test_a_failed_read_returns_the_reason_and_never_raises(error) -> None:
    with patch(_STORE, _store_returning(raises=error)):
        entries, why = _REAL_FETCH()
    assert entries is None and type(error).__name__ in why


def test_a_store_that_cannot_be_built_returns_the_reason_and_never_raises() -> None:
    with patch(_STORE, MagicMock(side_effect=RuntimeError("no endpoint"))):
        entries, why = _REAL_FETCH()
    assert entries is None and "RuntimeError" in why


def test_the_read_uses_a_short_timeout_not_the_clients_thirty_seconds() -> None:
    ctor = _store_returning({"canary_indexes": []})
    with patch(_STORE, ctor):
        _REAL_FETCH()
    assert ctor.call_args.kwargs.get("timeout") == recall_canary_health.ADMIN_READ_TIMEOUT_SECONDS
    assert 0 < recall_canary_health.ADMIN_READ_TIMEOUT_SECONDS <= 5.0


def test_held_indexes_among_other_red_ones_are_counted_apart() -> None:
    body = _with_canary(green=1, red=3, unmeasured=0, held=2)
    r = _row(body)
    assert r.warn is True
    assert "2 per-collection indexes" in r.detail and "held" in r.detail
    assert "1 other" in r.detail and "red" in r.detail, "the plain red index is not dropped"


def test_the_held_row_is_the_standby_row_too_when_the_engine_is_a_standby() -> None:
    body = _golden("standby_with_canary_history")
    _canary(body).update(held=1)
    r = _row(body)
    assert "could not lift" in r.detail and "this engine is a standby" in r.detail


def test_an_engine_that_predates_the_held_count_reads_exactly_as_before() -> None:
    body = _golden("holder_with_held_canary")
    del _canary(body)["held"]
    r = _row(body)
    assert r.warn is True and "reads 1 per-collection index red" in r.detail
    assert "held" not in r.detail and "could not lift" not in r.detail


def test_a_held_count_of_zero_is_the_plain_red_row() -> None:
    zero = _row(_with_canary(held=0))
    assert zero.detail == _row(_golden("holder_with_canary")).detail
    assert "held" not in zero.detail


def test_a_green_canary_with_a_zero_held_count_is_unchanged() -> None:
    r = _row(_with_canary(green=4, red=0, unmeasured=1, held=0))
    assert r.ok is True and not r.warn and "held" not in r.detail


@pytest.mark.parametrize("bad", ["2", -1, True, 1.5, [1], {}], ids=repr)
def test_a_held_count_that_is_not_a_non_negative_int_could_not_be_read(bad) -> None:
    r = _row(_with_canary(held=bad))
    assert r.ok is False and r.warn is True and not r.fatal
    assert "could not read" in r.detail and "held" in r.detail


def test_the_admin_read_is_made_only_for_a_held_canary() -> None:
    with patch(_ADMIN_FETCH, side_effect=AssertionError("must not read the admin route")):
        assert _row(_golden("holder_with_canary")).warn is True
        assert _row(_with_canary(green=2, red=0, held=0)).ok is True
        assert _row(_with_canary(red=1, held=0)).warn is True


def test_a_failing_admin_read_never_breaks_the_row() -> None:
    with patch(_ADMIN_FETCH, side_effect=RuntimeError("boom")):
        r = _row(_golden("holder_with_held_canary"))
    assert r.warn is True and "held" in r.detail and "could not lift" in r.detail


def test_an_admin_body_this_client_cannot_read_leaves_the_count_row() -> None:
    for bad in ("x", [1, "x", None], [{"red_unfixed": "x"}], [{"red_unfixed": {"held": False}}]):
        with patch(_ADMIN_FETCH, return_value=(bad, "")):
            r = _row(_golden("holder_with_held_canary"))
        assert r.warn is True and "held" in r.detail and "0.9536" not in r.detail, bad
