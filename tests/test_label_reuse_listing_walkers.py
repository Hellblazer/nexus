# SPDX-License-Identifier: AGPL-3.0-or-later
"""Walkers of a collection listing that census or backfill BY LABEL, run on a listing where a tombstone and a live row share one
label (RDR-229 P4.1 label reuse; nexus-3ufgc).

The engine's census and the backfill address a collection by label, and resolve a label live-first, so a listing that holds two rows of
one label must be walked once per label: a second walk reads the same live collection again and doubles every total built from it.
Three walkers kept a name list straight from the listing: ``nx t3 census-manifest-less --all``, ``nx t3 backfill-manifest`` with no
collection, and ``nx catalog doctor --visible-outside-manifest``. ``nx t3 census-manifest-less --collection`` takes one name from the
operator and ``_census_one_collection`` takes one, so neither walks a listing.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from click.testing import CliRunner

from nexus.catalog.manifest_backfill import BackfillResult
from nexus.commands.catalog_cmds.doctor import _run_visible_outside_manifest
from nexus.commands.t3 import _CENSUS_BUCKETS, t3
from tests.test_wbfpw26_visible_outside_manifest import KNOWLEDGE, _FakeT3, _ch, _no_titles

_LABEL = "knowledge__reused__bge-base-en-v15-768__v1"
_OTHER = "knowledge__other__bge-base-en-v15-768__v1"
_NO_SUCC = "retired_no_successor"


def _shared_rows(name: str = _LABEL) -> list[dict]:
    """What the real listing sends for a reused label: the live row first, its tombstone after (``by_label``)."""
    return [
        {"name": name, "collection_id": 20, "stored_count": 5, "lifecycle_state": "live", "content_type": "knowledge"},
        {"name": name, "collection_id": 10, "stored_count": 3, "lifecycle_state": "live", "content_type": "knowledge",
         "superseded_by": _NO_SUCC, "superseded_by_id": 10},
    ]


class _CensusClient:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows
        self.calls: list[str] = []

    def list_collections(self, lifecycle_state=None, *, strict: bool = False, routing: bool = False) -> list[dict]:
        return self._rows

    def manifest_less_census(self, collection: str, limit: int = 100, offset: int = 0) -> dict:
        self.calls.append(collection)
        return {"collection": collection, "returned": 0, "chashes": {b: [] for b in _CENSUS_BUCKETS}, "owners": {},
                "totals": {b: 0 for b in _CENSUS_BUCKETS}, "scope_chunk_total": 5}


def test_census_all_reads_a_shared_label_once(monkeypatch) -> None:
    client = _CensusClient([*_shared_rows(), {"name": _OTHER, "stored_count": 1, "lifecycle_state": "live"}])
    monkeypatch.setattr("nexus.db.make_t3", lambda: client)
    result = CliRunner().invoke(t3, ["census-manifest-less", "--all", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert client.calls == [_LABEL, _OTHER], "one census per label, listing order"
    assert [c["collection"] for c in payload["collections"]] == [_LABEL, _OTHER]
    assert payload["collections_discovered"] == 2


def test_backfill_manifest_with_no_collection_processes_a_shared_label_once(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEXUS_BACKFILL_STATE_FILE", str(tmp_path / "state.json"))
    cat = MagicMock()
    cat.list_collections.return_value = [*_shared_rows(), {"name": _OTHER}]
    seen: list[str] = []

    def fake_backfill(_cat, _t3, collection, **kw):
        seen.append(collection)
        return BackfillResult(collection=collection)

    with (
        patch("nexus.commands.t3._make_catalog", return_value=cat),
        patch("nexus.commands.t3._make_t3_for_backfill", return_value=MagicMock()),
        patch("nexus.catalog.manifest_backfill.backfill_manifest_for_collection", fake_backfill),
    ):
        result = CliRunner().invoke(t3, ["backfill-manifest", "--no-dry-run"])
    assert result.exit_code == 0, result.output
    assert seen == [_LABEL, _OTHER], "one backfill per label, registry order"


class _SharedLabelFakeT3(_FakeT3):
    """The doctor's fake, listing each label's tombstone beside it as the real listing does for a reused label."""

    def list_collections(self):
        rows = super().list_collections()
        return [r for row in rows for r in (row, {**row, "collection_id": 10, "superseded_by": _NO_SUCC, "superseded_by_id": 10})]


def test_visible_outside_manifest_check_reads_a_shared_label_once(monkeypatch) -> None:
    _no_titles(monkeypatch)
    t3_fake = _SharedLabelFakeT3({KNOWLEDGE: {"superseded": [_ch(1), _ch(2)]}})
    report = _run_visible_outside_manifest(t3=t3_fake)
    assert [c[0] for c in t3_fake.census_calls] == [KNOWLEDGE], "one census per label"
    assert report["collections_total"] == 1
    assert report["total"] == 2 and report["checked"] == 2, "the label's superseded chunks counted once, not once per row"


def test_collection_health_enumerates_a_shared_label_once(monkeypatch) -> None:
    """``nx collection health`` built one row per listing entry, every figure of it read by label: a shared label showed twice."""
    from nexus.collection_health import _default_enumerate_collections  # noqa: PLC0415 — deferred, as the module's own import

    client = _CensusClient([*_shared_rows(), {"name": _OTHER, "stored_count": 1, "lifecycle_state": "live"}])
    monkeypatch.setattr("nexus.db.make_t3", lambda: client)
    assert _default_enumerate_collections() == [_LABEL, _OTHER]


def test_name_vs_embed_dim_probes_a_shared_label_once(monkeypatch) -> None:
    """Each probe is by label, so a second probe of a shared label doubled ``checked`` and repeated any mismatch."""
    from nexus.commands.catalog_cmds.doctor import _run_name_vs_embed_dim  # noqa: PLC0415 — deferred, as the module's own import

    class _Col:
        def get(self, **kw):
            return {"ids": ["a"]}

    class _T3:
        def __init__(self) -> None:
            self.opened: list[str] = []

        def list_collections(self):
            return _shared_rows()

        def get_or_create_collection(self, name):
            self.opened.append(name)
            return _Col()

        def get_embeddings(self, name, ids):
            return [[0.0] * 3]  # not 768: a mismatch, so a doubled probe shows twice

    fake = _T3()
    monkeypatch.setattr("nexus.db.make_t3", lambda: fake)
    report = _run_name_vs_embed_dim()
    assert fake.opened == [_LABEL]
    assert report["checked"] == 1 and len(report["mismatches"]) == 1
