# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""HttpTupleStore (bead nexus-em75s.9, RDR-205 Phase 2 Step 1) against the
real engine substrate (``t2_service_env`` — ``tests/_engine_substrate.py``),
plus a few pure-client-side behaviors (the 8 KB pre-send guard, the
timeout-ordering arithmetic, the parked-502 gateway retry) that do not need
a live tuple row and are cheaper and more deterministic as mock-transport /
monkeypatch tests than as engine round trips.

Eight templates are loaded at engine boot (``service/src/main/resources/
tuples/templates/{aspects,board,board-ci,lock,mailbox,memory-notice,queue,session-state}.yaml``; the
``ledger/<session_id>`` template was retired by nexus-onjvw and
``directory/<name>`` by nexus-hczdo.2.1). The tests below exercise mailbox and
board, plus ``lock/<resource>`` as the ``id_from=keys`` reply target:

  - ``mailbox/<address>``: keys ``[to]``, dims ``{from (required), kind,
    correlation_id, address_kind}``, ``id_from=keys+nonce``,
    ``id_dims=[from]``, ``take.enabled=true``, ``max_attempts=3``,
    ``max_lease_seconds=900``, ``retention_seconds=604800``.
  - ``board/<topic>`` (RDR-211): keys ``[topic]``, dims ``{from (required),
    kind}``, ``id_from=keys+nonce``, ``id_dims=[from]``, ``take.enabled=false``,
    ``retention_seconds=604800``, ``max_body_bytes=1024``.

``t2_service_env`` mints a FRESH tenant per test function and the engine's
tenant tables carry forced RLS, so tests reusing the SAME literal subspace
name never collide with each other. The one exception is the tuple-space's
park-cap counters (``TupleWaitRegistry``), which are per-JVM-process, NOT
per-tenant — the park-cap test below uses a per-run-unique claimant string
for exactly that reason.
"""
from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, wait as futures_wait

import httpx
import pytest

import nexus.db.t2._refreshable_client as refreshable
from nexus.db.t2.http_tuple_store import (
    ClaimNotFoundError,
    ClaimOwnershipError,
    HttpTupleStore,
    LeaseTooLongError,
    ParkCapExceededError,
    ReplyNotWrittenError,
    ReplySpec,
    RequestTooLargeError,
    SchemaViolationError,
    TakeDisabledError,
    TimeoutTooLongError,
    TooLargeError,
    TtlTooLongError,
    TupleError,
    UnknownSubspaceError,
    _ERROR_CLASSES_BY_CODE,
    _MAX_BODY_BYTES,
    _MAX_CLAIMANT_BYTES,
    _MAX_CLAIM_ID_BYTES,
    _MAX_FIELD_VALUE_BYTES,
    _MAX_NONCE_BYTES,
    _MAX_REQUEST_BODY_BYTES,
    _MAX_SUBSPACE_BYTES,
    _MAX_WAIT_SPECS,
    _PARK_TIMEOUT_MARGIN_S,
    _check_field_size,
    _check_request_size,
    _raise_typed,
)
from nexus.db.t2.records import Announce, ParkStats, TupleRow, WaitResult, WaitSpec
from tests._settle import settle


@pytest.fixture(autouse=True)
def _clean_rejected_session_memo(monkeypatch: pytest.MonkeyPatch) -> None:
    # The rejected-session-token memo is process-wide (nexus-z1xox); keep one
    # test's rejection out of the next test in the same worker.
    monkeypatch.setattr(HttpTupleStore, "_rejected_sessions", {})


def _out_board(store: "HttpTupleStore", subspace: str, topic: str = "a1") -> str:
    """Write one ``board/<topic>`` row: the take-disabled bundled template
    (the stand-in for the retired ledger in the read-only and census tests)."""
    return store.out(
        subspace, {"topic": topic}, {"from": "sess-a"}, None, nonce=_uniq("nonce"),
    )


def _uniq(label: str) -> str:
    return f"{label}-{uuid.uuid4().hex[:10]}"


# ── out ──────────────────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestOut:
    def test_out_then_rd_returns_the_written_tuple(self, t2_service_env, monkeypatch) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        tuple_id = store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hello",
            nonce=_uniq("nonce"),
        )
        assert isinstance(tuple_id, str) and len(tuple_id) == 64
        int(tuple_id, 16)  # lowercase hex, RDR-086 convention

        rows = store.rd(f"mailbox/{addr}", {"to": addr}, n=2)
        assert len(rows) == 1, f"expected one row, got {len(rows)}"
        row = rows[0]
        assert isinstance(row, TupleRow)
        assert row.id == tuple_id
        assert row.subspace == f"mailbox/{addr}"
        assert row.template == "mailbox/<address>"
        assert row.keys == {"to": addr}
        assert row.dims == {"from": "sender-a"}
        assert row.body == "hello"
        assert row.claim_state is None
        assert row.claimant is None
        assert not hasattr(row, "claim_id")

        # nexus-ztwp4 (F3 step 2), carried here rather than in a test of its own so
        # it costs no extra tenant: the fixture's minted T1 session stamps the row
        # with the session ID (never the token), and an in_ returns it on the claim.
        session_id = os.environ["NX_T1_SESSION_ID"]
        assert os.environ["NX_T1_SESSION"] != session_id
        assert (row.sender_session, row.sender_session_known) == (session_id, True)
        claimed = store.in_(f"mailbox/{addr}", {"to": addr}, claimant=addr, lease_s=30)
        assert claimed is not None and claimed[0].sender_session == session_id

        # nexus-x907o, same economy: an unclaimed row has no claimed_at; a claim stamps one,
        # the in_ result and a later rd agree on it, and a renew leaves it where it was.
        assert row.claimed_at is None
        assert claimed[0].claimed_at is not None
        held = store.rd(f"mailbox/{addr}", {"to": addr})[0]
        assert held.claimed_at == claimed[0].claimed_at
        store.renew(claimed[1], addr, 60)
        renewed = store.rd(f"mailbox/{addr}", {"to": addr})[0]
        assert renewed.claimed_at == claimed[0].claimed_at

        # nexus-p909o (RDR-235), same economy: a row written with a delay renders its available_at,
        # and the census counts it as available AND delayed, with no claimable row (a row that
        # was never delayed renders None).
        assert row.available_at is None
        delayed_addr = _uniq("delayed")
        store.out(
            f"mailbox/{delayed_addr}", {"to": delayed_addr}, {"from": "sender-a"}, "later",
            nonce=_uniq("nonce"), delay_s=300,
        )
        delayed_row = store.rd(f"mailbox/{delayed_addr}", {"to": delayed_addr})[0]
        assert delayed_row.available_at is not None
        census = store.subspace_stats(f"mailbox/{delayed_addr}")
        assert (census.available, census.delayed) == (1, 1)
        assert census.oldest_claimable_created_at is None and census.claimable_known is True

        # No token: the write lands, unstamped (null, but known: the engine rendered the key).
        monkeypatch.delenv("NX_T1_SESSION")
        a2 = _uniq("addr")
        store.out(f"mailbox/{a2}", {"to": a2}, {"from": "sender-a"}, "x", nonce=_uniq("n"))
        unstamped = store.rd(f"mailbox/{a2}", {"to": a2})[0]
        assert (unstamped.sender_session, unstamped.sender_session_known) == (None, True)

        # A token the engine does not know: AuthFilter 401s it, the client drops the
        # header and retries once, and the write still lands unstamped.
        monkeypatch.setenv("NX_T1_SESSION", "not-a-minted-token")
        a3 = _uniq("addr")
        store.out(f"mailbox/{a3}", {"to": a3}, {"from": "sender-a"}, "x", nonce=_uniq("n"))
        stale = store.rd(f"mailbox/{a3}", {"to": a3})[0]
        assert (stale.sender_session, stale.sender_session_known) == (None, True)

    def test_missing_nonce_on_keys_plus_nonce_template_is_schema_violation(
        self, t2_service_env,
    ) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        with pytest.raises(SchemaViolationError) as exc_info:
            store.out(f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi")
        assert exc_info.value.code == "SchemaViolation"

    def test_ttl_seconds_above_retention_is_ttl_too_long(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        with pytest.raises(TtlTooLongError) as exc_info:
            store.out(
                f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
                nonce=_uniq("nonce"), ttl_seconds=604800 + 1,
            )
        assert exc_info.value.code == "TtlTooLong"


# ── rd / rdp ─────────────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestRd:
    def test_rd_finds_nothing_before_out_and_the_row_after(self, t2_service_env) -> None:
        store = HttpTupleStore()
        session = _uniq("sess")
        assert store.rd(f"board/{session}", {"topic": "a1"}) == []

        _out_board(store, f"board/{session}")
        rows = store.rd(f"board/{session}", {"topic": "a1"}, n=2)
        assert len(rows) == 1, f"expected one row, got {len(rows)}"
        assert rows[0].keys == {"topic": "a1"}

    def test_unknown_subspace_is_unknown_subspace_error(self, t2_service_env) -> None:
        store = HttpTupleStore()
        with pytest.raises(UnknownSubspaceError) as exc_info:
            store.rd(_uniq("bogus/nothing"))
        assert exc_info.value.code == "UnknownSubspace"

    def test_timeout_s_above_the_engine_cap_is_timeout_too_long(self, t2_service_env) -> None:
        store = HttpTupleStore()
        session = _uniq("sess")
        with pytest.raises(TimeoutTooLongError) as exc_info:
            store.rd(f"board/{session}", {"topic": "a1"}, timeout_s=26)
        assert exc_info.value.code == "TimeoutTooLong"


@pytest.mark.t2_tenant
class TestRdp:
    def test_rdp_is_a_non_blocking_probe(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        assert store.rdp(f"mailbox/{addr}", {"to": addr}) == []

        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        rows = store.rdp(f"mailbox/{addr}", {"to": addr}, n=2)
        assert len(rows) == 1, f"expected one row, got {len(rows)}"

    def test_unknown_subspace_is_unknown_subspace_error(self, t2_service_env) -> None:
        store = HttpTupleStore()
        with pytest.raises(UnknownSubspaceError):
            store.rdp(_uniq("bogus/nothing"))


# ── in_ / inp ────────────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestIn:
    def test_out_then_in_claims_the_tuple(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        result = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30)
        assert result is not None
        row, claim_id = result
        assert isinstance(row, TupleRow)
        assert row.claim_state == "claimed"
        assert row.claimant == "c1"
        assert isinstance(claim_id, str) and claim_id

        # Claimed rows are invisible to a second in_() by a different claimant.
        assert store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c2", lease_s=30) is None

    def test_in_against_take_disabled_template_is_take_disabled(self, t2_service_env) -> None:
        store = HttpTupleStore()
        session = _uniq("sess")
        _out_board(store, f"board/{session}")
        with pytest.raises(TakeDisabledError) as exc_info:
            store.in_(f"board/{session}", {"topic": "a1"}, claimant="c1", lease_s=30)
        assert exc_info.value.code == "TakeDisabled"


@pytest.mark.t2_tenant
class TestInp:
    def test_inp_claims_without_blocking(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        result = store.inp(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30)
        assert result is not None
        row, claim_id = result
        assert row.claim_state == "claimed"
        assert claim_id

    def test_inp_probe_miss_returns_none(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        assert store.inp(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30) is None

    def test_lease_s_above_max_lease_seconds_is_lease_too_long(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        with pytest.raises(LeaseTooLongError) as exc_info:
            store.inp(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=900 + 1)
        assert exc_info.value.code == "LeaseTooLong"


# ── ack / nack ───────────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestAck:
    def test_ack_consumes_the_row(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        row, claim_id = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30)

        store.ack(claim_id, "c1")

        # Acked rows are never returned by rd (RDR-205 §Technical Design
        # "Operations": "Acked rows are never returned").
        assert store.rd(f"mailbox/{addr}", {"to": addr}) == []
        census = store.subspace_stats(f"mailbox/{addr}")
        assert census.consumed == 1
        assert census.available == 0
        assert census.claimed == 0

    def test_ack_with_bogus_claim_id_is_claim_not_found(self, t2_service_env) -> None:
        store = HttpTupleStore()
        with pytest.raises(ClaimNotFoundError) as exc_info:
            store.ack(str(uuid.uuid4()), "c1")
        assert exc_info.value.code == "ClaimNotFound"


@pytest.mark.t2_tenant
class TestNack:
    def test_nack_releases_the_claim(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        row, claim_id = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30)

        store.nack(claim_id, "c1")

        rows = store.rd(f"mailbox/{addr}", {"to": addr}, n=2)
        assert len(rows) == 1, f"expected one row, got {len(rows)}"
        assert rows[0].claim_state is None
        assert rows[0].claimant is None

    def test_nack_by_the_wrong_claimant_is_claim_ownership(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        row, claim_id = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30)

        with pytest.raises(ClaimOwnershipError) as exc_info:
            store.nack(claim_id, "not-c1")
        assert exc_info.value.code == "ClaimOwnership"


# ── release (RDR-211 Phase 1 Step 1, bead nexus-rplay.2) ────────────────────


@pytest.mark.t2_tenant
class TestRelease:
    def test_release_ends_the_claim_without_counting_an_attempt(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        row, claim_id = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30)
        assert row.attempts == 0

        store.release(claim_id, "c1")

        rows = store.rd(f"mailbox/{addr}", {"to": addr}, n=2)
        assert len(rows) == 1, f"expected one row, got {len(rows)}"
        assert rows[0].claim_state is None
        assert rows[0].claimant is None
        assert rows[0].attempts == 0, "release must not count an attempt (unlike nack)"

        # the released row is re-claimable by a different claimant
        row2, claim_id2 = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c2", lease_s=30)
        assert row2.body == "hi"
        assert claim_id2 != claim_id

    def test_release_wakes_a_parked_in(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "wake-me",
            nonce=_uniq("nonce"),
        )
        _row, claim_id = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="holder", lease_s=30)
        waiter = _uniq("waiter")  # per-claimant park counts are JVM-global: a run-unique claimant

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                store.in_, f"mailbox/{addr}", {"to": addr}, claimant=waiter, lease_s=30, timeout_s=8,
            )
            settle(
                lambda: store.park_stats().per_claimant.get(waiter, 0) < 1 and f"{waiter} not parked",
                what="the background in_'s park",
            )
            store.release(claim_id, "holder")
            result = future.result(timeout=10)
        assert result is not None, "release must signal the parked in after commit"
        woken_row, woken_claim_id = result
        assert woken_row.body == "wake-me"
        assert woken_claim_id != claim_id

    def test_release_of_an_unknown_claim_is_claim_not_found(self, t2_service_env) -> None:
        store = HttpTupleStore()
        with pytest.raises(ClaimNotFoundError) as exc_info:
            store.release(uuid.uuid4().hex, "c1")
        assert exc_info.value.code == "ClaimNotFound"

    def test_release_by_the_wrong_claimant_is_claim_ownership(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        _row, claim_id = store.in_(f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30)
        with pytest.raises(ClaimOwnershipError) as exc_info:
            store.release(claim_id, "not-c1")
        assert exc_info.value.code == "ClaimOwnership"

    def test_release_rejects_empty_arguments_before_sending(self, t2_service_env) -> None:
        store = HttpTupleStore()
        for bad in ({"claim_id": "", "claimant": "c1"}, {"claim_id": "x", "claimant": ""}):
            with pytest.raises(ValueError):
                store.release(bad["claim_id"], bad["claimant"])


@pytest.mark.t2_tenant
class TestReleaseAgainstAnOldEngine:
    """Mirrors ``TestRenewAgainstAnOldEngine``: an engine predating
    ``/release`` must fail loud, never silently no-op."""

    @staticmethod
    def _engine_404(monkeypatch, **response_kw) -> None:
        def _404(*_a, **_k):
            request = httpx.Request("POST", "http://engine/v1/tuples/release")
            response = httpx.Response(404, request=request, **response_kw)
            raise httpx.HTTPStatusError("404", request=request, response=response)

        monkeypatch.setattr(refreshable.RefreshableHttpStoreMixin, "_post", _404)

    def test_the_real_old_engine_body_stays_a_bare_http_error(self, monkeypatch) -> None:
        self._engine_404(monkeypatch, json={"error": "unknown tuples op: /release"})
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.release("claim-1", "c1")

    def test_an_unparseable_404_body_also_stays_a_bare_http_error(
        self, monkeypatch,
    ) -> None:
        self._engine_404(monkeypatch, text="Not Found")
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.release("claim-1", "c1")

    def test_a_recognised_code_in_a_404_still_maps_to_its_typed_error(
        self, monkeypatch,
    ) -> None:
        self._engine_404(monkeypatch, json={"error": "ClaimNotFound", "detail": "gone"})
        store = HttpTupleStore()
        with pytest.raises(ClaimNotFoundError):
            store.release("claim-1", "c1")


# ── registry / census ────────────────────────────────────────────────────


class TestClaimedAtWire:
    """nexus-x907o: the claim start parses off the wire, and an engine that
    renders no such key (one predating it) reads as None, never an error."""

    def test_the_key_parses_and_its_absence_reads_as_none(self) -> None:
        from nexus.db.t2.http_tuple_store import _body_to_tuple_row

        stamp = "2026-10-22T12:00:00.123456Z"
        assert _body_to_tuple_row({"claimed_at": stamp}).claimed_at == stamp
        assert _body_to_tuple_row({"claimed_at": None}).claimed_at is None
        assert _body_to_tuple_row({}).claimed_at is None


class TestDelayedVisibilityWire:
    """nexus-p909o (RDR-235): the row's `available_at` and the census's `delayed` and
    `oldest_claimable_created_at` parse off the wire, and an engine that renders none of
    them (one predating engine-service-v0.1.170) reads as unknown, never as an error."""

    def test_the_row_key_parses_and_its_absence_reads_as_none(self) -> None:
        from nexus.db.t2.http_tuple_store import _body_to_tuple_row

        stamp = "2026-10-30T01:02:03.456789Z"
        assert _body_to_tuple_row({"available_at": stamp}).available_at == stamp
        assert _body_to_tuple_row({"available_at": None}).available_at is None
        assert _body_to_tuple_row({}).available_at is None

    def test_the_census_keys_parse(self) -> None:
        from nexus.db.t2.http_tuple_store import _body_to_census

        stamp = "2026-10-30T01:02:03.456789Z"
        census = _body_to_census({
            "subspace": "aspects", "available": 4, "delayed": 3,
            "oldest_claimable_created_at": stamp,
        })
        assert (census.delayed, census.oldest_claimable_created_at) == (3, stamp)
        assert census.claimable_known is True

    def test_a_present_null_is_known_and_means_no_claimable_row(self) -> None:
        from nexus.db.t2.http_tuple_store import _body_to_census

        census = _body_to_census({"subspace": "aspects", "available": 2, "delayed": 2,
                                  "oldest_claimable_created_at": None})
        assert census.oldest_claimable_created_at is None
        assert census.claimable_known is True, "key present: the engine can say, and says none"

    def test_an_engine_without_the_keys_reads_as_unknown(self) -> None:
        from nexus.db.t2.http_tuple_store import _body_to_census

        census = _body_to_census({"subspace": "aspects", "available": 2})
        assert census.delayed == 0
        assert census.oldest_claimable_created_at is None
        assert census.claimable_known is False, "key missing: this engine cannot say"


class TestRegistry:
    @pytest.mark.t2_tenant
    def test_registry_carries_all_v1_templates(self, t2_service_env) -> None:
        store = HttpTupleStore()
        reg = store.registry()
        assert reg["digest"]
        names = {t["name"] for t in reg["templates"]}
        assert {"mailbox/<address>", "board/<topic>"} <= names
        assert "directory/<name>" not in names, "retired by nexus-hczdo.2.1"
        assert "ledger/<session_id>" not in names, "retired by nexus-onjvw"


@pytest.mark.t2_tenant
class TestSubspaceList:
    def test_subspace_list_filters_by_prefix(self, t2_service_env) -> None:
        store = HttpTupleStore()
        session = _uniq("sess")
        subspace = f"board/{session}"
        _out_board(store, subspace)

        censuses = store.subspace_list(prefix=subspace)
        assert len(censuses) == 1
        assert censuses[0].subspace == subspace
        assert censuses[0].total == 1
        assert censuses[0].available == 1

    def test_subspace_list_with_no_limit_returns_a_plain_list_not_a_tuple(self, t2_service_env) -> None:
        """nexus-xapt8: the pre-paging call shape must be unchanged -- a plain
        list, not (rows, next_cursor) -- for a caller (like the
        tuples.oldest_unclaimed doctor row) that never opts into paging."""
        store = HttpTupleStore()
        session = _uniq("sess")
        subspace = f"board/{session}"
        _out_board(store, subspace)

        result = store.subspace_list(prefix=subspace)
        assert isinstance(result, list)
        assert len(result) == 1

    def test_subspace_list_with_limit_pages_to_completion(self, t2_service_env) -> None:
        store = HttpTupleStore()
        prefix = f"board/{_uniq('page')}-"
        sessions = [f"{prefix}{i}" for i in range(5)]
        for session in sessions:
            _out_board(store, session)

        collected: list = []
        after = None
        pages = 0
        while True:
            rows, next_cursor = store.subspace_list(prefix=prefix, limit=2, after=after)
            assert isinstance(rows, list)
            collected.extend(rows)
            pages += 1
            assert pages <= 10, "paging loop must terminate -- runaway guard"
            if next_cursor is None:
                break
            after = next_cursor

        assert pages == 3  # 5 subspaces at limit=2: 2, 2, 1
        assert sorted(c.subspace for c in collected) == sorted(sessions)

    def test_subspace_list_with_limit_and_nothing_truncated_has_no_cursor(self, t2_service_env) -> None:
        store = HttpTupleStore()
        session = _uniq("sess")
        subspace = f"board/{session}"
        _out_board(store, subspace)

        rows, next_cursor = store.subspace_list(prefix=subspace, limit=100)
        assert len(rows) == 1
        assert next_cursor is None


@pytest.mark.t2_tenant
class TestSubspaceStats:
    def test_subspace_stats_matches_a_written_row(self, t2_service_env) -> None:
        store = HttpTupleStore()
        session = _uniq("sess")
        subspace = f"board/{session}"
        _out_board(store, subspace)

        census = store.subspace_stats(subspace)
        assert census.subspace == subspace
        assert census.total == 1
        assert census.available == 1
        assert census.claimed == 0
        assert census.dead == 0
        assert census.consumed == 0

    def test_empty_subspace_is_refused_client_side(self, t2_service_env) -> None:
        store = HttpTupleStore()
        with pytest.raises(ValueError):
            store.subspace_stats("")


# ── ParkCapExceeded (RDR-205 Test Plan: "a claimant's fifth") ─────────────


class TestParkCapExceeded:
    @pytest.mark.t2_tenant
    def test_a_claimants_fifth_concurrent_park_is_refused(self, t2_service_env) -> None:
        """Per-claimant park cap defaults to 4 (``NX_TUPLE_PARK_CAP_
        PER_CLAIMANT``, ``TupleWaitRegistry.DEFAULT_PARK_CAP_PER_CLAIMANT``).
        ``claimant`` is process-JVM-global (not tenant-scoped) so this test
        uses a run-unique claimant string to stay isolated from any other
        concurrently-running test under xdist.
        """
        store = HttpTupleStore()
        addr = _uniq("addr")
        subspace = f"mailbox/{addr}"
        claimant = _uniq("parkcap-claimant")
        # A valid, never-matching pattern -- the template's required "to"
        # key is present, but no out() ever wrote this address, so every
        # call finds nothing on its first (non-blocking) probe and moves
        # to park.
        pattern = {"to": addr}

        def _park(timeout_s: int) -> object:
            return store.in_(subspace, pattern, claimant=claimant, lease_s=30, timeout_s=timeout_s)

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_park, 8) for _ in range(4)]
            # The 4 background calls must reach the actual park (past their
            # own non-blocking first probe) before this thread issues the 5th.
            settle(
                lambda: (n := store.park_stats().per_claimant.get(claimant, 0)) < 4 and {"parked": n},
                what="the four background parks",
            )

            with pytest.raises(ParkCapExceededError) as exc_info:
                store.in_(subspace, pattern, claimant=claimant, lease_s=30, timeout_s=8)
            assert exc_info.value.code == "ParkCapExceeded"

            done, not_done = futures_wait(futures, timeout=15)
            assert not not_done, "background parked calls did not finish in time"
            for f in done:
                assert f.result() is None, "no tuple was ever written for this address"


# ── 8 KB pre-send guard (RDR-205 Test Plan: "over 8 KB with a body under it") ──


def _httpx_json_body_len(payload: dict) -> int:
    """The exact byte length httpx puts on the wire for *payload* as a
    JSON request body -- via httpx's own public ``json=`` request-building
    path (``httpx.Request``), not a hand-copied ``json.dumps`` literal
    (nexus-em75s.42 review fix: a literal restates ``_check_request_size``'s
    own implementation, so a drift between that literal and httpx's real
    encoder would go unnoticed by both the guard and a test built the same
    way; this measures against whatever httpx version ``>=0.27,<1.0`` is
    actually installed, not one snapshot of its separators/ensure_ascii/
    allow_nan choice)."""
    return len(httpx.Request("POST", "http://example.invalid", json=payload).content)


class TestPreSendGuard:
    def test_a_payload_at_the_cap_is_accepted(self) -> None:
        payload = {"subspace": "x", "keys": {"to": "y" * 10}}
        assert _httpx_json_body_len(payload) < _MAX_REQUEST_BODY_BYTES
        _check_request_size(payload)  # must not raise

    def test_a_payload_exactly_at_the_cap_boundary_is_accepted(self) -> None:
        """Pads a payload until httpx's REAL wire encoding is exactly
        ``_MAX_REQUEST_BODY_BYTES`` (sized via ``_httpx_json_body_len``,
        never a recomputed ``json.dumps`` literal), pinning the guard's
        inclusive boundary against the installed httpx's own byte count
        (nexus-em75s.42 review fix, item 6)."""
        payload: dict = {"subspace": "x", "keys": {"to": ""}}
        base = _httpx_json_body_len(payload)
        payload["keys"]["to"] = "y" * (_MAX_REQUEST_BODY_BYTES - base)
        assert _httpx_json_body_len(payload) == _MAX_REQUEST_BODY_BYTES
        _check_request_size(payload)  # exactly at the cap -- must not raise

    def test_one_byte_over_the_cap_via_httpx_encoding_is_refused(self) -> None:
        """The mirror of the boundary-accepted test above: one byte past
        ``_MAX_REQUEST_BODY_BYTES``, measured the same way (real httpx
        encoding, not a literal), is refused."""
        payload: dict = {"subspace": "x", "keys": {"to": ""}}
        base = _httpx_json_body_len(payload)
        payload["keys"]["to"] = "y" * (_MAX_REQUEST_BODY_BYTES - base + 1)
        assert _httpx_json_body_len(payload) == _MAX_REQUEST_BODY_BYTES + 1
        with pytest.raises(RequestTooLargeError):
            _check_request_size(payload)

    def test_over_8kb_serialised_request_is_refused_before_any_send(self) -> None:
        store = HttpTupleStore.__new__(HttpTupleStore)

        def _must_not_be_called(*_a, **_k):  # pragma: no cover - only fires on failure
            raise AssertionError("super()._post was called -- the pre-send guard did not fire")

        original = refreshable.RefreshableHttpStoreMixin._post
        refreshable.RefreshableHttpStoreMixin._post = _must_not_be_called
        try:
            # The tuple BODY itself is small ("a"), but "keys" carries a
            # value long enough to push the SERIALISED request over 8 KB --
            # this is the exact scenario RDR-205's Test Plan names: "a
            # serialised request over 8 KB with a body under it".
            oversized_keys = {"to": "x" * (_MAX_REQUEST_BODY_BYTES + 200)}
            with pytest.raises(RequestTooLargeError):
                store._post("/out", {"subspace": "mailbox/x", "keys": oversized_keys, "body": "a"})
        finally:
            refreshable.RefreshableHttpStoreMixin._post = original


# ── Per-field size pre-checks (bead nexus-r7xao) ────────────────────────────


def _no_send_store() -> HttpTupleStore:
    """A store whose ``_post``/``_get`` must never be called — every test in
    this class exercises a check that fires BEFORE any network attempt."""
    store = HttpTupleStore.__new__(HttpTupleStore)
    return store


class TestCheckFieldSize:
    """Unit-level boundary proof of :func:`_check_field_size` itself, ahead
    of the per-method integration proofs below."""

    def test_none_value_always_passes(self) -> None:
        _check_field_size("body", None, 0)  # must not raise, even at limit 0

    def test_value_at_the_limit_passes(self) -> None:
        _check_field_size("x", "a" * 10, 10)

    def test_value_one_byte_over_the_limit_refused(self) -> None:
        with pytest.raises(TooLargeError) as exc_info:
            _check_field_size("x", "a" * 11, 10)
        assert "field 'x'" in str(exc_info.value)
        assert "11 bytes" in str(exc_info.value)
        assert "limit of 10 bytes" in str(exc_info.value)

    def test_multibyte_character_counts_bytes_not_length(self) -> None:
        # "é" is 2 bytes UTF-8, 1 char -- a length()-based check would halve
        # the effective limit and wrongly pass this at the byte boundary.
        value = "é" * 5  # 10 bytes, 5 chars
        _check_field_size("x", value, 10)  # exactly at the byte cap -- passes
        with pytest.raises(TooLargeError):
            _check_field_size("x", "é" * 6, 10)  # 12 bytes -- over

    def test_never_echoes_the_value(self) -> None:
        with pytest.raises(TooLargeError) as exc_info:
            _check_field_size("body", "SECRET" * 100, 10)
        assert "SECRET" not in str(exc_info.value)


class TestOutFieldSizeGuard:
    def test_subspace_over_cap_refused_before_any_send(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.out("a" * (_MAX_SUBSPACE_BYTES + 1), {"to": "x"})

    def test_key_value_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.out("mailbox/x", {"to": "a" * (_MAX_FIELD_VALUE_BYTES + 1)})

    def test_dim_value_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.out("mailbox/x", {"to": "x"}, {"from": "a" * (_MAX_FIELD_VALUE_BYTES + 1)})

    def test_nonce_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.out("mailbox/x", {"to": "x"}, nonce="n" * (_MAX_NONCE_BYTES + 1))

    def test_body_over_global_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.out("mailbox/x", {"to": "x"}, body="b" * (_MAX_BODY_BYTES + 1))

    def test_body_at_global_cap_reaches_the_transport(self) -> None:
        """Proves the guard's boundary is INCLUSIVE (a body exactly at the
        cap is not refused client-side) by getting far enough to hit the
        (patched-away) transport, rather than asserting an absence."""
        store = _no_send_store()
        called = {}

        def _fake_post(self, path, payload, **kwargs):
            called["payload"] = payload
            return {"id": "a" * 64}

        original = refreshable.RefreshableHttpStoreMixin._post
        refreshable.RefreshableHttpStoreMixin._post = _fake_post
        try:
            store.out("mailbox/x", {"to": "x"}, body="b" * _MAX_BODY_BYTES)
        finally:
            refreshable.RefreshableHttpStoreMixin._post = original
        assert called.get("payload", {}).get("body") == "b" * _MAX_BODY_BYTES


class TestReadAndClaimFieldSizeGuard:
    def test_rd_subspace_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.rd("a" * (_MAX_SUBSPACE_BYTES + 1))

    def test_rd_pattern_value_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.rd("mailbox/x", {"to": "a" * (_MAX_FIELD_VALUE_BYTES + 1)})

    def test_rdp_subspace_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.rdp("a" * (_MAX_SUBSPACE_BYTES + 1))

    def test_in_claimant_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.in_("mailbox/x", {"to": "x"}, claimant="c" * (_MAX_CLAIMANT_BYTES + 1), lease_s=60)

    def test_in_pattern_value_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.in_("mailbox/x", {"to": "a" * (_MAX_FIELD_VALUE_BYTES + 1)}, claimant="c", lease_s=60)

    def test_inp_claimant_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.inp("mailbox/x", {"to": "x"}, claimant="c" * (_MAX_CLAIMANT_BYTES + 1), lease_s=60)


class TestClaimOpsFieldSizeGuard:
    def test_ack_claim_id_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.ack("c" * (_MAX_CLAIM_ID_BYTES + 1), "claimant")

    def test_ack_claimant_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.ack("claim-id", "c" * (_MAX_CLAIMANT_BYTES + 1))

    def test_ack_reply_body_over_cap_refused(self) -> None:
        store = _no_send_store()
        reply = ReplySpec("mailbox/x", {"to": "x"}, body="b" * (_MAX_BODY_BYTES + 1))
        with pytest.raises(TooLargeError):
            store.ack("claim-id", "claimant", reply=reply)

    def test_ack_reply_subspace_over_cap_refused(self) -> None:
        store = _no_send_store()
        reply = ReplySpec("a" * (_MAX_SUBSPACE_BYTES + 1), {"to": "x"})
        with pytest.raises(TooLargeError):
            store.ack("claim-id", "claimant", reply=reply)

    def test_nack_claim_id_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.nack("c" * (_MAX_CLAIM_ID_BYTES + 1), "claimant")

    def test_renew_claimant_over_cap_refused(self) -> None:
        store = _no_send_store()
        with pytest.raises(TooLargeError):
            store.renew("claim-id", "c" * (_MAX_CLAIMANT_BYTES + 1), 60)


class TestTooLargeErrorIsBothBaseClasses:
    """Pins the bead nexus-r7xao contract: a caller catching EITHER the
    pre-existing ``RequestTooLargeError`` or the shared ``TupleError``
    hierarchy still catches a size refusal, from either direction."""

    def test_caught_by_request_too_large_error(self) -> None:
        store = _no_send_store()
        with pytest.raises(RequestTooLargeError):
            store.out("a" * (_MAX_SUBSPACE_BYTES + 1), {"to": "x"})

    def test_caught_by_tuple_error(self) -> None:
        store = _no_send_store()
        with pytest.raises(TupleError):
            store.out("a" * (_MAX_SUBSPACE_BYTES + 1), {"to": "x"})

    def test_engine_side_too_large_is_also_a_request_too_large_error(self) -> None:
        exc = _status_error(413, "TooLarge", "field 'body' is 5000 bytes, exceeding the limit of 4096 bytes")
        with pytest.raises(RequestTooLargeError):
            _raise_typed(exc)


# ── HTTP timeout ordering (above timeout_s so the server's cap fires first) ──


class TestTimeoutOrdering:
    def test_rd_park_timeout_is_above_timeout_s(self, monkeypatch: pytest.MonkeyPatch) -> None:
        store = HttpTupleStore.__new__(HttpTupleStore)
        captured: dict = {}

        def fake_post(self, path, payload, **kwargs):
            captured.update(kwargs, path=path)
            return {"results": []}

        monkeypatch.setattr(HttpTupleStore, "_post", fake_post)
        store.rd("mailbox/x", timeout_s=10)
        assert (captured["path"], captured["timeout"]) == ("/wait", 10 + _PARK_TIMEOUT_MARGIN_S)

    def test_rd_with_no_timeout_s_passes_no_timeout_override(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = HttpTupleStore.__new__(HttpTupleStore)
        captured: dict = {}

        def fake_post(self, path, payload, **kwargs):
            captured.update(kwargs, path=path)
            return {"tuples": []}

        monkeypatch.setattr(HttpTupleStore, "_post", fake_post)
        store.rd("mailbox/x")
        assert (captured["path"], captured["timeout"]) == ("/rd", None)

    def test_in_park_timeout_is_above_timeout_s(self, monkeypatch: pytest.MonkeyPatch) -> None:
        store = HttpTupleStore.__new__(HttpTupleStore)
        captured: dict = {}

        def fake_post(self, path, payload, **kwargs):
            captured.update(kwargs)
            return {"tuple": None, "claim_id": None}

        monkeypatch.setattr(HttpTupleStore, "_post", fake_post)
        store.in_("mailbox/x", {"to": "x"}, claimant="c1", lease_s=30, timeout_s=7)
        assert captured["timeout"] == 7 + _PARK_TIMEOUT_MARGIN_S


# ── Parked 502 retries within the bounded gateway policy ──────────────────


class TestGatewayRetry:
    def test_a_parked_rd_receiving_a_502_retries_and_returns_the_tuple(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("NX_SERVICE_TOKEN", "test-token")
        store = HttpTupleStore(base_url="https://mock.test")

        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            if len(calls) == 1:
                return httpx.Response(502, text="bad gateway")
            return httpx.Response(200, json={"results": [{"subspace": "mailbox/x", "tuples": [{
                "id": "a" * 64, "subspace": "mailbox/x", "template": "mailbox/<address>",
                "keys": {"to": "x"}, "dims": {"from": "y"}, "body": "hi",
                "claim_state": None, "claimant": None, "lease_until": None,
                "attempts": 0, "consumed_at": None, "consumed_by": None,
                "expires_at": None, "created_at": None,
            }]}]})

        store._client = httpx.Client(
            base_url="https://mock.test", transport=httpx.MockTransport(handler),
        )

        rows = store.rd("mailbox/x", {"to": "x"}, timeout_s=5)

        assert calls == ["/v1/tuples/wait", "/v1/tuples/wait"]  # a blocking ascending rd rides /wait
        assert len(rows) == 1
        assert rows[0].id == "a" * 64


# ── Typed-error mapping (pure function -- no network, no engine) ──────────


def _status_error(status: int, error_code: str | None, detail: str | None) -> httpx.HTTPStatusError:
    body: dict = {}
    if error_code is not None:
        body["error"] = error_code
    if detail is not None:
        body["detail"] = detail
    request = httpx.Request("POST", "http://x.test/v1/tuples/out")
    response = httpx.Response(status, json=body, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


class TestTypedErrorMapping:
    """Every op's client-side error handling ultimately runs through
    ``_raise_typed`` — this is the shared "does classification actually
    classify" proof, including the operations (``registry``,
    ``subspace_list``) that have no engine-side typed-error path of their
    own to exercise against the real substrate."""

    @pytest.mark.parametrize("code,cls", sorted(_ERROR_CLASSES_BY_CODE.items()))
    def test_each_recognised_code_maps_to_its_class(
        self, code: str, cls: type[TupleError],
    ) -> None:
        # The status code itself is irrelevant to _raise_typed's
        # classification (it reads the "error" field, not the bare
        # status -- see test_status_code_alone_cannot_disambiguate_
        # shared_statuses below), so any status works here.
        exc = _status_error(400, code, "the detail")
        with pytest.raises(cls) as exc_info:
            _raise_typed(exc)
        assert exc_info.value.code == code
        assert str(exc_info.value) == "the detail"
        assert exc_info.value.__cause__ is exc

    def test_unrecognised_error_code_falls_through_unchanged(self) -> None:
        exc = _status_error(404, "SomeFutureCode", "not one of the thirteen")
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            _raise_typed(exc)
        assert exc_info.value is exc

    def test_non_json_body_falls_through_unchanged(self) -> None:
        request = httpx.Request("GET", "http://x.test/v1/tuples/registry")
        response = httpx.Response(401, text="unauthorized", request=request)
        exc = httpx.HTTPStatusError("HTTP 401", request=request, response=response)
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            _raise_typed(exc)
        assert exc_info.value is exc

    def test_status_code_alone_cannot_disambiguate_shared_statuses(self) -> None:
        """``UnknownSubspace`` and ``ClaimNotFound`` are both 404 —
        classification MUST read the ``error`` field, not the bare status."""
        unknown = _status_error(404, "UnknownSubspace", "no template for x")
        not_found = _status_error(404, "ClaimNotFound", "no live claim")
        with pytest.raises(UnknownSubspaceError):
            _raise_typed(unknown)
        with pytest.raises(ClaimNotFoundError):
            _raise_typed(not_found)


# ── renew (nexus-h61dl.8, RDR-206 Phase 2) ───────────────────────────────


@pytest.mark.t2_tenant
class TestRenew:
    """``renew`` extends a live claim's lease without touching attempts.

    TWO CEILINGS, TWO BEHAVIOURS, and they do not collapse into one rule
    (confirmed against TupleRepository by the engine author, 2026-09-12):
    a requested duration ABOVE the template's ``max_lease_seconds`` is
    REFUSED with ``LeaseTooLong``, while a duration inside that cap on a
    tuple whose own expiry is nearer is silently CLIPPED to the expiry
    (``DSL.least(candidate, TUPLES.EXPIRES_AT)``). A test that treats them
    as one ceiling passes for the wrong reason. The RDR said "capped at"
    in prose and ``LeaseTooLong`` in the same item's error list; the
    prose was amended, but the ambiguity is why these are separate tests.
    """

    def _claimed(self, store: HttpTupleStore, lease_s: int = 30):
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"),
        )
        row, claim_id = store.in_(
            f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=lease_s,
        )
        return addr, row, claim_id

    def test_renew_moves_the_lease_forward(self, t2_service_env) -> None:
        store = HttpTupleStore()
        _addr, row, claim_id = self._claimed(store, lease_s=30)
        before = datetime.fromisoformat(row.lease_until)

        after = store.renew(claim_id, "c1", 300)

        assert isinstance(after, datetime)
        assert after.tzinfo is not None, (
            "an aware datetime, or a naive one silently mis-compares against "
            "the engine's UTC (the nexus-rph82 JVM-local-vs-GMT class)"
        )
        assert after > before

    def test_renew_returns_the_engines_lease_until_not_a_local_computation(
        self, t2_service_env,
    ) -> None:
        """The grant is clipped in SQL against the LIVE row, so ``lease_until``
        can come back EARLIER than ``now + lease_s``. Recomputing it
        client-side would look like a harmless local optimisation and would
        disagree with the engine in exactly the window RDR-206 Phase 1's
        whole-phase finding was about, so the client surfaces what the engine
        said. Driven with a tuple whose TTL is shorter than the lease asked
        for: the clip is observable only because the two differ."""
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender-a"}, "hi",
            nonce=_uniq("nonce"), ttl_seconds=60,
        )
        _row, claim_id = store.in_(
            f"mailbox/{addr}", {"to": addr}, claimant="c1", lease_s=30,
        )
        asked_for = 600
        before = datetime.now(timezone.utc)
        granted = store.renew(claim_id, "c1", asked_for)
        delta_s = (granted - before).total_seconds()

        # NOT `granted < before + asked_for`: the client's clock is read
        # AFTER the engine's, so that comparison holds even when nothing was
        # clipped, and the test would pass with the clip deleted. Bound it
        # against the TUPLE's 60 s ttl instead, well clear of the 600 s that
        # an unclipped grant would return. Measured 2026-09-12: 60.0 s.
        assert delta_s <= 120, (
            f"expected the grant clipped to the tuple's ~60 s expiry, got "
            f"{delta_s:.1f}s -- an unclipped engine returns ~{asked_for}s and "
            "a client that recomputed now+lease_s would report the same wrong "
            "instant"
        )
        assert delta_s > 0, "a renew that grants nothing is not a renew"

    def test_renew_by_the_wrong_claimant_is_claim_ownership(self, t2_service_env) -> None:
        store = HttpTupleStore()
        _addr, _row, claim_id = self._claimed(store)
        with pytest.raises(ClaimOwnershipError) as exc_info:
            store.renew(claim_id, "someone-else", 60)
        assert exc_info.value.code == "ClaimOwnership"

    def test_renew_of_an_unknown_claim_is_claim_not_found(self, t2_service_env) -> None:
        store = HttpTupleStore()
        self._claimed(store)
        with pytest.raises(ClaimNotFoundError) as exc_info:
            store.renew(uuid.uuid4().hex, "c1", 60)
        assert exc_info.value.code == "ClaimNotFound"

    def test_renew_above_max_lease_seconds_is_refused_not_capped(
        self, t2_service_env,
    ) -> None:
        """The FIRST ceiling. Compared against ``max_lease_seconds`` alone,
        with no remaining-TTL term, and it REFUSES."""
        store = HttpTupleStore()
        _addr, _row, claim_id = self._claimed(store)
        with pytest.raises(LeaseTooLongError) as exc_info:
            store.renew(claim_id, "c1", 900 + 1)
        assert exc_info.value.code == "LeaseTooLong"

    def test_renew_rejects_empty_arguments_before_sending(self, t2_service_env) -> None:
        store = HttpTupleStore()
        for bad in ({"claim_id": "", "claimant": "c1"}, {"claim_id": "x", "claimant": ""}):
            with pytest.raises(ValueError):
                store.renew(bad["claim_id"], bad["claimant"], 60)


@pytest.mark.t2_tenant
class TestRenewAgainstAnOldEngine:
    """An engine predating ``/renew`` must produce a LOUD failure, never a
    silent no-op that would let a caller believe its lease was extended
    while the claim quietly lapses underneath it.

    The first version of this test posted a bare ``text="Not Found"`` body,
    which is NOT what an old engine sends. It passed, but through the
    json-parse-failed branch of ``_raise_typed`` rather than the branch the
    real response takes — the same defect class as an assertion satisfied by
    clock skew: right answer, wrong reason, and no coverage of the path that
    actually runs. ``engine-service-v0.1.116`` answers the unknown route
    from its switch default with a real JSON body carrying a real ``error``
    field whose VALUE is unrecognised, so the miss happens at the code
    lookup, not at the parse. Both shapes are now driven."""

    @staticmethod
    def _engine_404(monkeypatch, **response_kw) -> None:
        def _404(*_a, **_k):
            request = httpx.Request("POST", "http://engine/v1/tuples/renew")
            response = httpx.Response(404, request=request, **response_kw)
            raise httpx.HTTPStatusError("404", request=request, response=response)

        monkeypatch.setattr(refreshable.RefreshableHttpStoreMixin, "_post", _404)

    def test_the_real_v0_1_116_body_stays_a_bare_http_error(self, monkeypatch) -> None:
        """The shape an old engine actually sends: valid JSON, an ``error``
        field, an unrecognised code. Exercises the code-lookup miss."""
        self._engine_404(monkeypatch, json={"error": "unknown tuples op: /renew"})
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.renew("claim-1", "c1", 60)

    def test_an_unparseable_404_body_also_stays_a_bare_http_error(
        self, monkeypatch,
    ) -> None:
        """The other branch: a proxy or edge answering with non-JSON."""
        self._engine_404(monkeypatch, text="Not Found")
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.renew("claim-1", "c1", 60)

    def test_a_recognised_code_in_a_404_still_maps_to_its_typed_error(
        self, monkeypatch,
    ) -> None:
        """Guards the boundary from the other side: the fall-through must be
        driven by the code being UNRECOGNISED, not by the status being 404.
        ClaimNotFound is a 404 too, and it must still map."""
        self._engine_404(monkeypatch, json={"error": "ClaimNotFound", "detail": "gone"})
        store = HttpTupleStore()
        with pytest.raises(ClaimNotFoundError):
            store.renew("claim-1", "c1", 60)


# ── wait (RDR-211 Phase 1 Step 1, bead nexus-rplay.4) ────────────────────────
#
# Internal transport only (RDR-211 Open Question 6, Sam's decision): the
# session MCP server's own lifespan waiter is the sole intended caller, so
# these tests exercise ``HttpTupleStore.wait`` directly rather than through
# any tool or CLI verb -- neither exists for it.


class TestWait:
    @pytest.mark.t2_tenant
    def test_wait_on_three_subspaces_returns_only_the_matching_one(
        self, t2_service_env,
    ) -> None:
        store = HttpTupleStore()
        addr_a, addr_b, addr_c = _uniq("a"), _uniq("b"), _uniq("c")
        store.out(
            f"mailbox/{addr_b}", {"to": addr_b}, {"from": "sender"}, "for-b",
            nonce=_uniq("nonce"),
        )

        specs = [
            WaitSpec(f"mailbox/{addr_a}", {"to": addr_a}),
            WaitSpec(f"mailbox/{addr_b}", {"to": addr_b}),
            WaitSpec(f"mailbox/{addr_c}", {"to": addr_c}),
        ]
        results = store.wait(specs, timeout_s=0)

        assert len(results) == 1, (
            f"expected only the matching subspace present, got "
            f"{[r.subspace for r in results]}"
        )
        assert isinstance(results[0], WaitResult)
        assert results[0].subspace == f"mailbox/{addr_b}"
        assert len(results[0].tuples) == 1
        assert results[0].tuples[0].body == "for-b"

    @pytest.mark.t2_tenant
    def test_wait_wakes_on_a_write_to_any_of_its_subspaces(self, t2_service_env) -> None:
        store = HttpTupleStore()
        addr_a, addr_b = _uniq("a"), _uniq("b")
        specs = [
            WaitSpec(f"mailbox/{addr_a}", {"to": addr_a}),
            WaitSpec(f"mailbox/{addr_b}", {"to": addr_b}),
        ]

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(store.wait, specs, 8)
            # A dwell, not a settle: wait() parks with no claimant, and the only
            # gauge is engine-wide, so other xdist workers' parks move it.
            time.sleep(1.0)  # let the background call reach its actual park
            store.out(
                f"mailbox/{addr_b}", {"to": addr_b}, {"from": "sender"}, "arrived",
                nonce=_uniq("nonce"),
            )
            results = future.result(timeout=10)

        assert len(results) == 1
        assert results[0].subspace == f"mailbox/{addr_b}"
        assert results[0].tuples[0].body == "arrived"

    @pytest.mark.t2_tenant
    def test_wait_cursor_round_trip_sees_nothing_new_on_a_second_call(
        self, t2_service_env,
    ) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": "sender"}, "first",
            nonce=_uniq("nonce"),
        )
        first = store.wait([WaitSpec(f"mailbox/{addr}", {"to": addr})], timeout_s=0)
        assert len(first) == 1 and len(first[0].tuples) == 1
        row = first[0].tuples[0]
        cursor = (row.created_at, row.id)

        second = store.wait(
            [WaitSpec(f"mailbox/{addr}", {"to": addr}, since=cursor)], timeout_s=0,
        )
        assert second == [], "a subspace with nothing new must be absent, not empty"

    def test_wait_with_35_specs_is_refused_client_side_before_any_request(
        self, monkeypatch,
    ) -> None:
        """The client-side mirror of the engine's own
        ``MAX_WAIT_SUBSPACES`` refusal (mutation-checked: deleting the
        client-side guard turns this into a live HTTP call this spy
        would catch)."""
        assert _MAX_WAIT_SPECS == 34

        def _must_not_be_called(*_a, **_k):  # pragma: no cover - only fires on failure
            raise AssertionError("_post was called -- the client-side cap did not fire")

        monkeypatch.setattr(refreshable.RefreshableHttpStoreMixin, "_post", _must_not_be_called)
        store = HttpTupleStore.__new__(HttpTupleStore)
        specs = [WaitSpec(f"mailbox/{_uniq('x')}") for _ in range(_MAX_WAIT_SPECS + 1)]

        with pytest.raises(SchemaViolationError) as exc_info:
            store.wait(specs, timeout_s=0)
        assert exc_info.value.code == "SchemaViolation"

    @pytest.mark.t2_tenant
    def test_exactly_the_cap_is_accepted_client_side(self, t2_service_env) -> None:
        """The boundary companion to the refusal above: exactly
        ``_MAX_WAIT_SPECS`` subspaces must reach the engine, not be
        refused client-side."""
        store = HttpTupleStore()
        specs = [WaitSpec(f"mailbox/{_uniq('x')}") for _ in range(_MAX_WAIT_SPECS)]
        results = store.wait(specs, timeout_s=0)
        assert results == []  # none of these addresses were ever written to


class TestWaitPerSubscriberAnnounceSince:
    """Bead nexus-n36sw (code-review round): a real-engine round trip of a
    per-subscriber ``announce`` spec that also carries ``since``, proving
    the id-less wire shape end to end -- ``_since_payload`` omitting the
    ``id`` key for the empty-string sentinel, and ``TupleHandler
    .readSinceWatermark`` accepting a bare ``created_at`` on the other
    side -- against the real gate-jar engine, not the Python-side fake
    ``tests/test_mcp_channel.py`` models it with."""

    @pytest.mark.t2_tenant
    def test_since_excludes_a_pre_watermark_row_and_delivers_a_post_watermark_one(
        self, t2_service_env,
    ) -> None:
        store = HttpTupleStore()
        topic = _uniq("topic")
        subscriber = _uniq("subscriber")

        store.out(f"board/{topic}", {"topic": topic}, {"from": "writer"}, "before", nonce=_uniq("nonce"))

        # The watermark: the "before" post's own created_at, read back from
        # the real engine -- not a client-synthesized value. since is
        # STRICTLY greater-than, so the row it came from is excluded too,
        # exactly as one at or before the watermark should be.
        watermark_row = store.rd(f"board/{topic}", n=1)[0]
        since = (watermark_row.created_at, "")  # id-less: the wire shape readSinceWatermark accepts

        store.out(f"board/{topic}", {"topic": topic}, {"from": "writer"}, "after", nonce=_uniq("nonce"))

        spec = WaitSpec(
            f"board/{topic}", since=since,
            announce=Announce(interval_s=0, max=1, subscriber=subscriber),
        )
        results = store.wait([spec], timeout_s=0)

        assert len(results) == 1, f"expected exactly one due row (the post-watermark one), got {results}"
        assert [t.body for t in results[0].tuples] == ["after"], (
            "the pre-watermark 'before' post must be excluded from the candidate set; only 'after' is due"
        )


@pytest.mark.t2_tenant
class TestWaitAgainstAnOldEngine:
    """Mirrors ``TestRenewAgainstAnOldEngine``."""

    @staticmethod
    def _engine_404(monkeypatch, **response_kw) -> None:
        def _404(*_a, **_k):
            request = httpx.Request("POST", "http://engine/v1/tuples/wait")
            response = httpx.Response(404, request=request, **response_kw)
            raise httpx.HTTPStatusError("404", request=request, response=response)

        monkeypatch.setattr(refreshable.RefreshableHttpStoreMixin, "_post", _404)

    def test_the_real_old_engine_body_stays_a_bare_http_error(self, monkeypatch) -> None:
        self._engine_404(monkeypatch, json={"error": "unknown tuples op: /wait"})
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.wait([WaitSpec("mailbox/x", {"to": "x"})], timeout_s=0)

    def test_an_unparseable_404_body_also_stays_a_bare_http_error(self, monkeypatch) -> None:
        self._engine_404(monkeypatch, text="Not Found")
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.wait([WaitSpec("mailbox/x", {"to": "x"})], timeout_s=0)


# ── park_stats (RDR-211 Phase 1 Step 1, bead nexus-rplay.7) ──────────────────
#
# Internal transport only, same reasoning as ``wait`` above: a later
# ``nx doctor`` row bead is the intended consumer, so there is no tool or
# CLI verb here either.


@pytest.mark.t2_tenant
class TestParkStats:
    def test_park_stats_reports_the_six_fields(self, t2_service_env) -> None:
        store = HttpTupleStore()
        stats = store.park_stats()
        assert isinstance(stats, ParkStats)
        assert stats.max_global > 0
        assert stats.max_per_claimant > 0
        assert stats.global_in_use >= 0
        assert stats.refused_global >= 0
        assert stats.refused_claimant >= 0
        assert isinstance(stats.per_claimant, dict)

    def test_global_in_use_moves_while_a_parked_call_is_in_flight(
        self, t2_service_env,
    ) -> None:
        store = HttpTupleStore()
        addr = _uniq("addr")
        before = store.park_stats().global_in_use

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(store.rd, f"mailbox/{addr}", {"to": addr}, timeout_s=6)
            # A dwell, not a settle: rd() parks with no claimant, and the only
            # gauge is engine-wide, so other xdist workers' parks move it.
            time.sleep(1.5)  # let the background call reach its actual park
            during = store.park_stats().global_in_use
            assert during > before, (
                f"expected global_in_use to rise while a call is parked, "
                f"before={before} during={during}"
            )
            rows = future.result(timeout=10)
        assert rows == []  # nothing was ever written for this address


@pytest.mark.t2_tenant
class TestParkStatsAgainstAnOldEngine:
    """Mirrors ``TestRenewAgainstAnOldEngine``; ``park_stats`` is a GET,
    unlike ``renew``/``release``/``wait``."""

    @staticmethod
    def _engine_404(monkeypatch, **response_kw) -> None:
        def _404(*_a, **_k):
            request = httpx.Request("GET", "http://engine/v1/tuples/park_stats")
            response = httpx.Response(404, request=request, **response_kw)
            raise httpx.HTTPStatusError("404", request=request, response=response)

        monkeypatch.setattr(refreshable.RefreshableHttpStoreMixin, "_get", _404)

    def test_the_real_old_engine_body_stays_a_bare_http_error(self, monkeypatch) -> None:
        self._engine_404(monkeypatch, json={"error": "unknown tuples op: /park_stats"})
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.park_stats()

    def test_an_unparseable_404_body_also_stays_a_bare_http_error(self, monkeypatch) -> None:
        self._engine_404(monkeypatch, text="Not Found")
        store = HttpTupleStore()
        with pytest.raises(httpx.HTTPStatusError):
            store.park_stats()


# ── ack with a reply (nexus-h61dl.8) ─────────────────────────────────────


class TestReplySpec:
    """The shape is mirrored by the MCP tool and the CLI, so it is pinned
    here rather than left to whichever call site is written next."""

    def test_a_caller_supplied_nonce_is_refused_at_construction(self) -> None:
        """The engine REFUSES a nonce in the reply object rather than
        ignoring it -- it sets the nonce itself to hex(request tuple id).
        A frozen dataclass with no such field refuses it one layer earlier
        and without a round trip. Accepting-and-stripping would make the
        client the only layer that tolerates a nonce, which is the exact
        divergence the engine's refusal exists to prevent."""
        with pytest.raises(TypeError):
            ReplySpec(subspace="mailbox/a", keys={"to": "a"}, nonce="deadbeef")

    def test_payload_omits_absent_optionals(self) -> None:
        spec = ReplySpec(subspace="mailbox/a", keys={"to": "a"})
        assert spec.to_payload() == {"subspace": "mailbox/a", "keys": {"to": "a"}}

    def test_payload_carries_every_field_when_present(self) -> None:
        spec = ReplySpec(
            subspace="mailbox/a", keys={"to": "a"}, dims={"from": "b"},
            body="hi", ttl_seconds=60,
        )
        assert spec.to_payload() == {
            "subspace": "mailbox/a", "keys": {"to": "a"},
            "dims": {"from": "b"}, "body": "hi", "ttl_seconds": 60,
        }

    def test_an_empty_body_is_sent_and_empty_dims_are_omitted(self) -> None:
        """The out()-correspondence edge. ``out`` distinguishes ``body=None``
        (omit) from ``body=""`` (send -- an empty body is meaningful), and
        drops a falsy ``dims``. Writing ``if body:`` here instead of
        ``if body is not None:`` silently diverges from ``out`` for exactly
        one input, which is the kind of difference nobody notices."""
        spec = ReplySpec(subspace="mailbox/a", keys={"to": "a"}, dims={}, body="")
        payload = spec.to_payload()
        assert payload["body"] == ""
        assert "dims" not in payload

    @pytest.mark.t2_tenant
    def test_the_payload_matches_what_out_would_send_for_the_same_arguments(
        self, monkeypatch,
    ) -> None:
        """The invariant is held by two separate pieces of code -- ``out``'s
        inline payload construction and ``ReplySpec.to_payload`` -- with
        nothing tying them together, so it is asserted rather than trusted.
        The engine treats a reply object AS an out; a divergence here is a
        reply that cannot be written for arguments ``out`` accepts."""
        captured: dict[str, object] = {}

        def _capture(_self, path, payload, **_kw):
            captured["path"] = path
            captured["payload"] = payload
            return {"id": "0" * 64}

        monkeypatch.setattr(HttpTupleStore, "_post", _capture)
        store = HttpTupleStore()
        store.out("mailbox/a", {"to": "a"}, {"from": "b"}, "hi", ttl_seconds=60)

        out_payload = dict(captured["payload"])
        out_payload.pop("nonce", None)
        assert out_payload == ReplySpec(
            subspace="mailbox/a", keys={"to": "a"}, dims={"from": "b"},
            body="hi", ttl_seconds=60,
        ).to_payload()


@pytest.mark.t2_tenant
class TestAckWithReply:
    def _request_claimed_by(self, store: HttpTupleStore, reply_addr: str):
        addr = _uniq("addr")
        store.out(
            f"mailbox/{addr}", {"to": addr}, {"from": reply_addr}, "request",
            nonce=_uniq("nonce"),
        )
        _row, claim_id = store.in_(
            f"mailbox/{addr}", {"to": addr}, claimant="worker", lease_s=60,
        )
        return addr, claim_id

    def test_plain_ack_still_returns_none(self, t2_service_env) -> None:
        """The additive half: every existing caller posts /ack and discards
        the response, and must keep seeing exactly what it saw."""
        store = HttpTupleStore()
        _addr, claim_id = self._request_claimed_by(store, _uniq("replyto"))
        assert store.ack(claim_id, "worker") is None

    def test_ack_with_a_reply_returns_the_reply_id(self, t2_service_env) -> None:
        store = HttpTupleStore()
        reply_addr = _uniq("replyto")
        _addr, claim_id = self._request_claimed_by(store, reply_addr)

        reply_id = store.ack(
            claim_id, "worker",
            reply=ReplySpec(
                subspace=f"mailbox/{reply_addr}", keys={"to": reply_addr},
                dims={"from": "worker"}, body="done",
            ),
        )

        assert isinstance(reply_id, str) and len(reply_id) == 64
        int(reply_id, 16)

        # n=2, not the default n=1 (nexus-dd, RDR-206 Phase 2 review). With
        # the default the read can return at most one row, so "exactly one
        # reply exists" is satisfied by the READ'S LIMIT rather than by the
        # store's state, and a duplicate reply write passes unnoticed. Ask
        # for more than the expected count whenever the assertion IS the
        # count.
        rows = store.rd(f"mailbox/{reply_addr}", {"to": reply_addr}, n=2)
        assert [r.body for r in rows] == ["done"], (
            f"expected exactly one reply row, got {[r.body for r in rows]}"
        )
        assert rows[0].id == reply_id

    def test_a_reply_to_an_unresolvable_subspace_leaves_the_request_claimed(
        self, t2_service_env,
    ) -> None:
        """The refusal happens BEFORE the ack's transaction opens, so it is
        not a rollback -- the request is still claimed and still ackable by
        the same claimant. Mirrors the engine's own assertion in
        TupleAckWithReplyTest; without it a caller could reasonably assume a
        failed ack consumed the row anyway."""
        store = HttpTupleStore()
        _addr, claim_id = self._request_claimed_by(store, _uniq("replyto"))

        with pytest.raises(UnknownSubspaceError):
            store.ack(
                claim_id, "worker",
                reply=ReplySpec(subspace=_uniq("bogus/nowhere"), keys={"to": "x"}),
            )

        assert store.ack(claim_id, "worker") is None, (
            "the claim did not survive a refused reply"
        )

    def test_a_reply_to_a_keys_only_template_is_a_schema_violation(
        self, t2_service_env,
    ) -> None:
        """A reply target must resolve to a keys+nonce template; a lock is
        keys-only, so it is refused rather than silently given a nonce."""
        store = HttpTupleStore()
        session = _uniq("sess")
        store.out(f"lock/{session}", {"resource": session}, None, None)
        _addr, claim_id = self._request_claimed_by(store, _uniq("replyto"))

        with pytest.raises(SchemaViolationError):
            store.ack(
                claim_id, "worker",
                reply=ReplySpec(
                    subspace=f"lock/{session}",
                    keys={"resource": session},
                ),
            )

    def test_an_oversized_reply_body_trips_the_guard_before_sending(
        self, monkeypatch,
    ) -> None:
        """The 8 KB guard measures the SERIALISED request, so a reply body
        pushes an ack over a cap a bare ack could never reach. Asserts
        nothing was sent, not merely that it raised -- a guard that fires
        after the write has already left is not a guard."""
        sent: list[str] = []

        def _record(_self, path, *_a, **_kw):
            sent.append(path)
            return {}

        monkeypatch.setattr(refreshable.RefreshableHttpStoreMixin, "_post", _record)
        store = HttpTupleStore()

        with pytest.raises(RequestTooLargeError):
            store.ack(
                "claim-1", "worker",
                reply=ReplySpec(
                    subspace="mailbox/a", keys={"to": "a"},
                    body="x" * (_MAX_REQUEST_BODY_BYTES + 1),
                ),
            )
        assert sent == [], "the oversized ack reached the transport"


@pytest.mark.t2_tenant
class TestAckReplyAgainstAnOldEngine:
    """nexus-u7blf. engine-service-v0.1.116's handleAck reads the body as a
    map with FAIL_ON_UNKNOWN_PROPERTIES false, ignores ``reply``, consumes
    the request and answers ``{"acked":true}`` with no ``reply_id`` key at
    all. Before the guard, ``ack(reply=...)`` returned ``None`` there — the
    same value a plain ack returns — with the request gone and no reply
    written, so the caller could not tell a lost reply from a success.

    The discriminator is exact and needs no version probe: the RDR-206
    engine ALWAYS emits ``reply_id`` on /ack (null on a plain ack, hex when
    a reply was written — TupleHandler.handleAck), and v0.1.116 never emits
    it. Reachability is low (the release pins the engine identity), but the
    failure mode is silent data loss, which is the class this project
    refuses regardless of reachability.
    """

    @staticmethod
    def _engine_answering(monkeypatch, body: dict[str, object]) -> list[dict]:
        sent: list[dict] = []

        def _post(_self, path, payload, **_kw):
            sent.append({"path": path, "payload": payload})
            return body

        monkeypatch.setattr(refreshable.RefreshableHttpStoreMixin, "_post", _post)
        return sent

    def test_old_engine_dropping_a_reply_raises_and_says_the_request_is_gone(
        self, monkeypatch,
    ) -> None:
        self._engine_answering(monkeypatch, {"acked": True})
        store = HttpTupleStore()

        with pytest.raises(ReplyNotWrittenError) as exc_info:
            store.ack(
                "claim-1", "worker",
                reply=ReplySpec(subspace="mailbox/a", keys={"to": "a"}),
            )

        message = str(exc_info.value)
        assert "consumed" in message.lower(), (
            "the message must say the request WAS consumed, or a caller "
            "reasonably retries the ack and gets ClaimNotFound instead: "
            f"{message}"
        )

    def test_a_plain_ack_against_the_same_old_engine_stays_silent(
        self, monkeypatch,
    ) -> None:
        """Nothing was lost, so nothing is raised. A guard that fired here
        would break every existing caller against an older engine."""
        self._engine_answering(monkeypatch, {"acked": True})
        store = HttpTupleStore()
        assert store.ack("claim-1", "worker") is None

    def test_a_new_engine_returning_null_with_a_reply_sent_also_raises(
        self, monkeypatch,
    ) -> None:
        """Would be an engine defect rather than a version skew, but the
        caller's exposure is identical — request consumed, no reply — so it
        is caught by the same guard rather than by a key-presence test that
        would wave the null through."""
        self._engine_answering(monkeypatch, {"acked": True, "reply_id": None})
        store = HttpTupleStore()
        with pytest.raises(ReplyNotWrittenError):
            store.ack(
                "claim-1", "worker",
                reply=ReplySpec(subspace="mailbox/a", keys={"to": "a"}),
            )

    def test_a_plain_ack_against_the_rdr206_engine_returns_none_not_an_error(
        self, monkeypatch,
    ) -> None:
        """The RDR-206 engine sends reply_id: null on a plain ack. That is
        the normal path and must stay quiet."""
        self._engine_answering(monkeypatch, {"acked": True, "reply_id": None})
        store = HttpTupleStore()
        assert store.ack("claim-1", "worker") is None

    def test_the_happy_path_is_untouched(self, monkeypatch) -> None:
        self._engine_answering(monkeypatch, {"acked": True, "reply_id": "ab" * 32})
        store = HttpTupleStore()
        assert store.ack(
            "claim-1", "worker",
            reply=ReplySpec(subspace="mailbox/a", keys={"to": "a"}),
        ) == "ab" * 32
