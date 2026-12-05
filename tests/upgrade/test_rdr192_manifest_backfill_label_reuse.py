# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-192 manifest backfill rung over a registry listing where a tombstone and
a live row share a label (RDR-229 P4.1 label reuse; nexus-3ufgc).

The census asks the engine by label and the engine resolves a label live-first,
so the rung must measure one label once, against its live row, whatever order the
listing sends the rows in. Before the fix the rung keyed its listing by name (the
last row won) and walked every row (the live collection was read once per row).
"""
from __future__ import annotations

import pytest

import nexus.db as nexus_db
from nexus.upgrade_ladder.census_progress import CensusProgress
from nexus.upgrade_ladder.rungs.rdr192_manifest_backfill import _default_census
from tests.upgrade.test_rdr192_manifest_backfill_rung import InMemoryMemo

_LABEL = "knowledge__reused"
_BUCKETS = {"superseded": 0, "legacy-unmanifested": 0, "dead-owner": 0, "no-owner": 0, "unclassified": 0}


class _LiveFirstClient:
    """A listing client whose census answers by label from the LIVE row's figures, as the engine does."""

    def __init__(self, rows: list[dict], scope_by_label: dict[str, int], legacy_by_label: dict[str, int]) -> None:
        self._rows = rows
        self._scope = scope_by_label
        self._legacy = legacy_by_label
        self.censused: list[str] = []

    def list_collections(self, *, strict: bool = False) -> list[dict]:
        assert strict is True
        return self._rows

    def manifest_less_census(self, collection: str, limit: int = 100, offset: int = 0) -> dict:
        self.censused.append(collection)
        return {
            "totals": {**_BUCKETS, "legacy-unmanifested": self._legacy.get(collection, 0)},
            "scope_chunk_total": self._scope.get(collection, 0),
        }


def _live(stored: int, cid: int = 20) -> dict:
    return {"name": _LABEL, "collection_id": cid, "stored_count": stored}


def _tombstone(stored: int, cid: int = 10) -> dict:
    return {"name": _LABEL, "collection_id": cid, "stored_count": stored, "superseded_by": "retired_no_successor"}


def _patch(monkeypatch, client) -> None:
    monkeypatch.setattr(nexus_db, "make_t3", lambda **kw: client)


@pytest.mark.parametrize("tombstone_first", [False, True], ids=["tombstone-listed-after", "tombstone-listed-first"])
def test_an_empty_live_namesake_beside_a_tombstone_holding_chunks_does_not_stall_the_census(monkeypatch, tombstone_first) -> None:
    live, tomb = _live(0), _tombstone(7)
    client = _LiveFirstClient([tomb, live] if tombstone_first else [live, tomb], {_LABEL: 0}, {})
    _patch(monkeypatch, client)
    reading = _default_census()  # raised CensusUnavailable ("scope ... is empty") on the tombstone's stored_count
    assert client.censused == [_LABEL]
    assert [c.collection for c in reading.collections] == [_LABEL]


@pytest.mark.parametrize("tombstone_first", [False, True], ids=["tombstone-listed-after", "tombstone-listed-first"])
def test_a_non_empty_live_namesake_beside_a_tombstone_is_read_once_and_is_the_live_reading(monkeypatch, tombstone_first) -> None:
    live, tomb = _live(5), _tombstone(3)
    client = _LiveFirstClient([tomb, live] if tombstone_first else [live, tomb], {_LABEL: 5}, {_LABEL: 2})
    _patch(monkeypatch, client)
    reading = _default_census()
    assert client.censused == [_LABEL]
    assert len(reading.collections) == 1
    only = reading.collections[0]
    assert only.collection == _LABEL and only.scope_chunks == 5 and only.legacy_unmanifested == 2


@pytest.mark.parametrize("tombstone_first", [False, True], ids=["tombstone-listed-after", "tombstone-listed-first"])
def test_the_progress_note_keys_a_shared_label_by_its_live_rows_stored_count(monkeypatch, tombstone_first) -> None:
    """The note's stored-count guard must compare against the live row, not whichever row the listing sent last."""
    live, tomb = _live(5), _tombstone(3)
    client = _LiveFirstClient([tomb, live] if tombstone_first else [live, tomb], {_LABEL: 5}, {})
    _patch(monkeypatch, client)
    memo = InMemoryMemo()
    progress = CensusProgress(memo)
    _default_census(progress, "9.9.9")
    assert memo.note is not None and memo.note["entries"][_LABEL]["s"] == 5
    # a second session over the same listing serves the label from the note: no engine call
    client.censused.clear()
    again = _default_census(progress, "9.9.9")
    assert client.censused == []
    assert again.from_note == 1 and len(again.collections) == 1


def test_a_listing_with_no_shared_label_is_censused_row_by_row_in_listing_order(monkeypatch) -> None:
    rows = [{"name": "docs__b", "stored_count": 1}, {"name": "knowledge__a", "stored_count": 1}]
    client = _LiveFirstClient(rows, {"docs__b": 1, "knowledge__a": 1}, {})
    _patch(monkeypatch, client)
    reading = _default_census()
    assert client.censused == ["docs__b", "knowledge__a"]
    assert [c.collection for c in reading.collections] == ["docs__b", "knowledge__a"]
