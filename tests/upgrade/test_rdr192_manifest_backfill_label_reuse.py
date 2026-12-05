# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-192 manifest backfill rung over a registry where a tombstone and a live
row share a label (RDR-229 P4.1 label reuse; nexus-3ufgc).

The census asks the engine BY LABEL, and the engine resolves a label live-first
(else the newest tombstone); a retired id is refused on every route, so the rung
can never measure a tombstone that shares its label with a live row. The rung
therefore reads one row per label, the row the label resolves to, and counts the
tombstones it could not measure (``CensusReading.tombstone_unmeasured``).

The listing here is the REAL one: a real ``HttpVectorClient.list_collections``
over stats rows built the way the engine builds them. The engine's stats view
has a row only for a collection that physically holds chunks (a registered but
empty live row is ABSENT), each label's rows come live-first (``by_label``), and
the census answers from the row the label resolves to. Only the HTTP edge is
faked; the label rule lives in :class:`_Engine`, which models the engine's
(``CollectionIdReads.liveFirst``). No real producer lists a tombstone before its
live namesake (``_merge_stats_rows`` sorts through ``by_label``), so no test
here feeds that order.
"""
from __future__ import annotations

from dataclasses import dataclass

import pytest

import nexus.db as nexus_db
from nexus.db.http_vector_client import HttpVectorClient
from nexus.upgrade_ladder.census_progress import CensusProgress
from nexus.upgrade_ladder.rungs import rdr192_manifest_backfill as rung
from nexus.upgrade_ladder.rungs.rdr192_manifest_backfill import CensusUnavailable, _default_census
from tests.upgrade.test_rdr192_manifest_backfill_rung import InMemoryMemo

_LABEL = "knowledge__reused"
_NO_SUCC = "retired_no_successor"
_BUCKETS = {"superseded": 0, "legacy-unmanifested": 0, "dead-owner": 0, "no-owner": 0, "unclassified": 0}


@dataclass(frozen=True)
class _Row:
    """One registry row. ``stored`` is the physical chunk count; a row with none has no stats row."""

    cid: int
    stored: int
    tombstone: bool = False
    name: str = _LABEL
    legacy: int = 0


class _Engine:
    """The registry, the stats listing and the by-label census, as the engine answers them."""

    registry_client: "_Registry"

    def __init__(self, registry: list[_Row]) -> None:
        self.registry = registry
        self.censused: list[str] = []

    def stats(self) -> list[dict]:
        rows = []
        for r in self.registry:
            if r.stored <= 0:  # the view groups nexus.chunks: a collection with no chunk has no row
                continue
            row = {"name": r.name, "dim": 768, "count": 0 if r.tombstone else r.stored, "stored_count": r.stored,
                   "collection_id": r.cid, "lifecycle_state": "live"}
            if r.tombstone:
                row |= {"superseded_by": _NO_SUCC, "superseded_by_id": r.cid}
            rows.append(row)
        return rows

    def resolve(self, label: str) -> _Row:
        """Live first, else the newest tombstone (the engine's rule)."""
        group = sorted((r for r in self.registry if r.name == label), key=lambda r: (r.tombstone, -r.cid))
        return group[0]

    def census(self, collection: str, limit: int = 100, offset: int = 0) -> dict:
        self.censused.append(collection)
        row = self.resolve(collection)
        return {"totals": {**_BUCKETS, "legacy-unmanifested": row.legacy}, "scope_chunk_total": row.stored}


@pytest.fixture(autouse=True)
def _fresh_cache():
    from nexus import mcp_infra  # noqa: PLC0415 — deferred, as the module's other in-test imports

    mcp_infra.invalidate_collections_cache()
    yield
    mcp_infra.invalidate_collections_cache()


class _Registry:
    """The catalog's registry listing (``cat.list_collections()``): every registered row, an empty live one included."""

    def __init__(self, engine: _Engine, *, fail: Exception | None = None) -> None:
        self._engine = engine
        self._fail = fail
        self.reads = 0

    def list_collections(self, lifecycle_state: str | None = None, content_type: str | None = None) -> list[dict]:
        self.reads += 1
        if self._fail is not None:
            raise self._fail
        return [
            {"name": r.name, "collection_id": r.cid, "lifecycle_state": "live",
             **({"superseded_by": _NO_SUCC, "superseded_by_id": r.cid} if r.tombstone else {})}
            for r in self._engine.registry
        ]


def _install(monkeypatch, registry: list[_Row], *, registry_fails: Exception | None = None) -> _Engine:
    from nexus.catalog import factory  # noqa: PLC0415 — deferred, as the module's other in-test imports

    engine = _Engine(registry)
    engine.registry_client = _Registry(engine, fail=registry_fails)
    monkeypatch.setattr(factory, "make_catalog_reader", lambda *a, **kw: engine.registry_client)
    monkeypatch.setattr("nexus.db.http_vector_client._get", lambda path, *, tenant="default": engine.stats())
    client = HttpVectorClient()
    monkeypatch.setattr(client, "manifest_less_census", engine.census)
    monkeypatch.setattr(nexus_db, "make_t3", lambda **kw: client)
    return engine


def test_the_engine_listing_the_tests_run_on_is_live_first_and_omits_an_empty_live_row(monkeypatch) -> None:
    """Pin the premise of the whole file against the real client: the listing the rung reads."""
    _install(monkeypatch, [_Row(10, 7, tombstone=True), _Row(20, 0)])
    assert [(r["collection_id"], r.get("superseded_by")) for r in HttpVectorClient().list_collections(strict=True)] == [(10, _NO_SUCC)]
    _install(monkeypatch, [_Row(10, 3, tombstone=True), _Row(20, 5)])
    assert [r["collection_id"] for r in HttpVectorClient().list_collections(strict=True)] == [20, 10], "live row first"


def test_an_empty_live_namesake_beside_a_tombstone_holding_chunks_does_not_stall_the_census(monkeypatch) -> None:
    """The listing is [tombstone] alone: the empty live row has no stats row, and the engine's by-label census resolves to it
    (scope 0). Before the fix that raised CensusUnavailable ("scope is empty while the listing shows 7")."""
    engine = _install(monkeypatch, [_Row(10, 7, tombstone=True), _Row(20, 0)])
    tally = rung.CensusTally()
    reading = _default_census(tally=tally)
    assert engine.censused == [_LABEL]
    assert reading.collections == ()
    assert reading.tombstone_unmeasured == 1
    assert tally.stalled_at is None
    assert engine.registry_client.reads == 1, "the registry shows the live namesake the stats listing omits"
    assert "tombstone_unmeasured=1" in reading.summary()


def test_the_unmeasured_tombstone_is_not_written_to_the_progress_note(monkeypatch) -> None:
    """A skip is not a reading: nothing about it may be served from the note later."""
    _install(monkeypatch, [_Row(10, 7, tombstone=True), _Row(20, 0)])
    memo = InMemoryMemo()
    _default_census(CensusProgress(memo), "9.9.9")
    assert memo.note is None or _LABEL not in memo.note.get("entries", {})


def test_a_tombstone_only_label_with_an_empty_scope_over_stored_chunks_still_raises(monkeypatch) -> None:
    """No live row is registered, so the engine resolved the label to this very tombstone and read it as empty: the census read
    another tenant or collection, or its chunks vanished. The shadow exemption must not swallow that."""
    engine = _install(monkeypatch, [_Row(10, 7, tombstone=True)])
    monkeypatch.setattr(engine, "census", lambda collection, limit=100, offset=0: {"totals": dict(_BUCKETS), "scope_chunk_total": 0})
    client = HttpVectorClient()
    monkeypatch.setattr(client, "manifest_less_census", engine.census)
    monkeypatch.setattr(nexus_db, "make_t3", lambda **kw: client)
    tally = rung.CensusTally()
    with pytest.raises(CensusUnavailable, match="scope for knowledge__reused is empty while the listing shows 7"):
        _default_census(tally=tally)
    assert engine.registry_client.reads == 1, "the registry is asked once, for the one case that needs it"
    assert tally.stalled_at == _LABEL


def test_the_registry_is_not_read_when_no_tombstone_is_shadowed(monkeypatch) -> None:
    engine = _install(monkeypatch, [_Row(10, 3, tombstone=True), _Row(20, 5), _Row(1, 1, name="docs__b")])
    _default_census()
    assert engine.registry_client.reads == 0


def test_an_unreachable_registry_during_the_shadow_check_is_census_unavailable(monkeypatch) -> None:
    """The check cannot tell the two cases apart, so it fails closed and defers like any other unreachable engine call."""
    engine = _install(monkeypatch, [_Row(10, 7, tombstone=True), _Row(20, 0)], registry_fails=ConnectionError("registry down"))
    tally = rung.CensusTally()
    with pytest.raises(CensusUnavailable, match="registry down"):
        _default_census(tally=tally)
    assert engine.registry_client.reads == 1
    assert tally.stalled_at == _LABEL


def test_no_catalog_during_the_shadow_check_is_census_unavailable(monkeypatch) -> None:
    from nexus.catalog import factory  # noqa: PLC0415 — deferred, as the module's other in-test imports

    _install(monkeypatch, [_Row(10, 7, tombstone=True), _Row(20, 0)])
    monkeypatch.setattr(factory, "make_catalog_reader", lambda *a, **kw: None)
    with pytest.raises(CensusUnavailable, match="no catalog"):
        _default_census()


class _RawListing:
    """A hand-made listing and census, for rows the real client never builds."""

    def __init__(self, rows: list[dict], scope: int = 1) -> None:
        self._rows = rows
        self._scope = scope
        self.censused: list[str] = []

    def list_collections(self, *, strict: bool = False) -> list[dict]:
        return self._rows

    def manifest_less_census(self, collection: str, limit: int = 100, offset: int = 0) -> dict:
        self.censused.append(collection)
        return {"totals": dict(_BUCKETS), "scope_chunk_total": self._scope}


def test_a_live_row_with_an_empty_scope_over_a_stored_count_still_raises(monkeypatch) -> None:
    """The tombstone exemption must not mask a genuine fault on a LIVE row (the census read another tenant or collection)."""
    client = _RawListing([{"name": _LABEL, "collection_id": 20, "stored_count": 5}], scope=0)
    monkeypatch.setattr(nexus_db, "make_t3", lambda **kw: client)
    with pytest.raises(CensusUnavailable, match="scope for knowledge__reused is empty"):
        _default_census()


def test_a_non_empty_live_namesake_beside_a_tombstone_is_read_once_and_is_the_live_reading(monkeypatch) -> None:
    engine = _install(monkeypatch, [_Row(10, 3, tombstone=True, legacy=9), _Row(20, 5, legacy=2)])
    reading = _default_census()
    assert engine.censused == [_LABEL]
    (only,) = reading.collections
    assert only.collection == _LABEL and only.scope_chunks == 5 and only.legacy_unmanifested == 2
    assert reading.tombstone_unmeasured == 1, "the tombstone's own legacy chunks (9) are not reachable by label and are counted, not read"


def test_a_tombstone_only_label_is_read_once_against_its_newest_tombstone(monkeypatch) -> None:
    """No live row at all: the engine resolves the label to the newest tombstone and the census can measure it."""
    engine = _install(monkeypatch, [_Row(10, 4, tombstone=True, legacy=1)])
    reading = _default_census()
    assert engine.censused == [_LABEL]
    (only,) = reading.collections
    assert only.scope_chunks == 4 and only.legacy_unmanifested == 1
    assert reading.tombstone_unmeasured == 0


def test_two_tombstones_and_no_live_row_are_read_once_against_the_newest(monkeypatch) -> None:
    engine = _install(monkeypatch, [_Row(10, 4, tombstone=True, legacy=1), _Row(12, 6, tombstone=True, legacy=3)])
    memo = InMemoryMemo()
    reading = _default_census(CensusProgress(memo), "9.9.9")
    assert engine.censused == [_LABEL]
    (only,) = reading.collections
    assert only.scope_chunks == 6 and only.legacy_unmanifested == 3, "the id-12 tombstone's figures"
    assert reading.tombstone_unmeasured == 1, "the id-10 tombstone"
    assert memo.note is not None and memo.note["entries"][_LABEL]["s"] == 6, "the note is keyed by the row that was read"


def test_a_live_row_beside_two_tombstones_gives_one_live_reading(monkeypatch) -> None:
    engine = _install(monkeypatch, [_Row(10, 4, tombstone=True), _Row(12, 6, tombstone=True), _Row(20, 5, legacy=2)])
    reading = _default_census()
    assert engine.censused == [_LABEL]
    (only,) = reading.collections
    assert only.scope_chunks == 5 and only.legacy_unmanifested == 2
    assert reading.tombstone_unmeasured == 2


def test_the_progress_note_keys_a_shared_label_by_its_live_rows_stored_count(monkeypatch) -> None:
    """The note's stored-count guard must compare against the live row, not whichever row the listing sent last."""
    engine = _install(monkeypatch, [_Row(10, 3, tombstone=True), _Row(20, 5)])
    memo = InMemoryMemo()
    progress = CensusProgress(memo)
    _default_census(progress, "9.9.9")
    assert memo.note is not None and memo.note["entries"][_LABEL]["s"] == 5
    # a second session over the same listing serves the label from the note: no engine call
    engine.censused.clear()
    again = _default_census(progress, "9.9.9")
    assert engine.censused == []
    assert again.from_note == 1 and len(again.collections) == 1
    assert again.tombstone_unmeasured == 1, "counted from the listing, so a note-served session reports it too"


def test_a_listing_with_no_shared_label_is_censused_row_by_row_in_listing_order(monkeypatch) -> None:
    engine = _install(monkeypatch, [_Row(1, 1, name="docs__b"), _Row(2, 1, name="knowledge__a")])
    reading = _default_census()
    assert engine.censused == ["docs__b", "knowledge__a"]
    assert [c.collection for c in reading.collections] == ["docs__b", "knowledge__a"]
    assert reading.tombstone_unmeasured == 0


# ── a listing row with no usable name is a listing bug and stays loud ────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [{"stored_count": 1}, {"name": "", "stored_count": 1}, {"name": None, "stored_count": 1}],
                         ids=["missing", "empty", "none"])
@pytest.mark.parametrize("with_good_row", [False, True], ids=["only-bad-rows", "beside-a-good-row"])
def test_a_listing_row_with_no_name_fails_loud_and_reaches_no_engine_call(monkeypatch, bad, with_good_row) -> None:
    """Missing, "" and None all fail the census (KeyError, as a missing name always did: a listing bug, not a deferral), and a listing of ONLY such rows is not read as an empty tenant (which would skip the
    catalog cross-check and call the tenant clean)."""
    rows = [{"name": "docs__good", "stored_count": 1}, bad] if with_good_row else [bad]
    client = _RawListing(rows)
    monkeypatch.setattr(nexus_db, "make_t3", lambda **kw: client)
    with pytest.raises(KeyError, match="carries no name"):
        _default_census()
    assert client.censused == []
