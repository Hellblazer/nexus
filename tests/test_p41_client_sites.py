# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.1 A8 (nexus-p2m1x.35): the client sites that kept registry rows by name, run on shared-label rows.

Each test feeds a site the rows an engine sends after P4.1's label reuse: a live row and a tombstone of ONE label, with ids, and the
fixed ``retired_no_successor`` marker in the tombstone's ``superseded_by``. The same sites are also fed what an engine of today sends
(no ids, one row per label), because the client is released before label reuse and must work against both.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.db.http_vector_client import HttpVectorClient

L = "code__shared__bge-base-en-v15-768__v1"
SUCC = "code__succ__bge-base-en-v15-768__v1"
NO_SUCC = "retired_no_successor"

LIVE_STATS = {"name": L, "dim": 768, "count": 5, "stored_count": 5, "collection_id": 7, "content_type": "code", "owner_id": "shared",
              "embedding_model": "bge-base-en-v15-768", "lifecycle_state": "live"}
DEAD_STATS = {"name": L, "dim": 768, "count": 0, "stored_count": 3, "collection_id": 3, "content_type": "code", "owner_id": "shared",
              "embedding_model": "bge-base-en-v15-768", "lifecycle_state": "live", "superseded_by": NO_SUCC, "superseded_by_id": 3}
OLD_STATS = {"name": "code__old__bge-base-en-v15-768__v1", "dim": 768, "count": 0, "stored_count": 2, "collection_id": 2,
             "content_type": "code", "owner_id": "old", "embedding_model": "bge-base-en-v15-768", "lifecycle_state": "live",
             "superseded_by": SUCC, "superseded_by_id": 9}


@pytest.fixture(autouse=True)
def _fresh_cache():
    from nexus import mcp_infra  # noqa: PLC0415 — deferred, as the module's other in-test imports

    mcp_infra.invalidate_collections_cache()
    yield
    mcp_infra.invalidate_collections_cache()


def _patch_get(monkeypatch, rows: list[dict]) -> None:
    monkeypatch.setattr("nexus.db.http_vector_client._get", lambda path, *, tenant="default": rows)


# ---- the stats merge ---------------------------------------------------------------------------------------------------------


def test_a_shared_label_is_two_listed_collections_not_one(monkeypatch):
    _patch_get(monkeypatch, [DEAD_STATS, LIVE_STATS])
    listed = HttpVectorClient().list_collections()
    assert [(r["name"], r["collection_id"]) for r in listed] == [(L, 7), (L, 3)], "the live row first, each row its own entry"
    live, dead = listed
    assert live["count"] == 5 and dead["count"] == 0 and dead["stored_count"] == 3
    assert dead["superseded_by"] == NO_SUCC and dead["superseded_by_id"] == 3, "the id of the successor is kept where the engine sends it"
    assert "superseded_by_id" not in live


def test_one_collection_in_two_dims_is_still_one_entry(monkeypatch):
    a = {**LIVE_STATS, "dim": 384, "count": 2, "stored_count": 2}
    b = {**LIVE_STATS, "dim": 768, "count": 3, "stored_count": 3}
    _patch_get(monkeypatch, [a, b])
    (only,) = HttpVectorClient().list_collections()
    assert only["count"] == 5 and only["collection_id"] == 7


def test_rows_with_no_id_merge_by_name_as_they_did(monkeypatch):
    a = {k: v for k, v in LIVE_STATS.items() if k != "collection_id"} | {"dim": 384, "count": 2, "stored_count": 2}
    b = {k: v for k, v in LIVE_STATS.items() if k != "collection_id"} | {"dim": 768, "count": 3, "stored_count": 3}
    _patch_get(monkeypatch, [a, b])
    (only,) = HttpVectorClient().list_collections()
    assert only["count"] == 5 and "collection_id" not in only


def test_a_routing_listing_keeps_both_rows_of_a_shared_label(monkeypatch):
    routing = [{k: v for k, v in r.items() if k not in ("dim", "count", "stored_count")} for r in (LIVE_STATS, DEAD_STATS)]
    _patch_get(monkeypatch, routing)
    listed = HttpVectorClient().list_collections(routing=True)
    assert [r["collection_id"] for r in listed] == [7, 3]
    assert all("count" not in r for r in listed)


def test_the_live_listing_drops_the_tombstone_and_keeps_the_live_row_of_its_label(monkeypatch):
    _patch_get(monkeypatch, [DEAD_STATS, LIVE_STATS])
    live = HttpVectorClient().list_live_collections()
    assert [r["collection_id"] for r in live] == [7]


# ---- the collection-row cache ------------------------------------------------------------------------------------------------


def test_the_cache_answers_a_label_with_its_live_row_and_an_id_with_its_own(monkeypatch):
    from nexus import mcp_infra  # noqa: PLC0415

    _patch_get(monkeypatch, [DEAD_STATS, LIVE_STATS])
    rows = HttpVectorClient().list_collections()
    mcp_infra.prime_collections_cache(list(reversed(rows)))   # the order a caller primes in does not decide

    assert mcp_infra.get_collection_names().count(L) == 1, "a label is one name"
    assert mcp_infra.get_collection_row(L, refresh=False)["collection_id"] == 7, "the label resolves to its live row"
    assert mcp_infra.get_collection_counts()[L] == 5, "and to its live row's count"
    dead = mcp_infra.get_collection_row_by_id(3)
    assert dead is not None and dead["name"] == L and dead["superseded_by"] == NO_SUCC
    live = mcp_infra.get_collection_row_by_id(7)
    assert live is not None and live["name"] == L and not live.get("superseded_by")
    assert mcp_infra.get_collection_row_by_id(99) is None


def test_get_collection_row_by_id_answers_from_a_stats_row_that_carries_the_id(monkeypatch):
    """Before A8 the stats rows carried no ``collection_id``, so the id read always answered None."""
    from nexus import mcp_infra  # noqa: PLC0415

    _patch_get(monkeypatch, [LIVE_STATS])
    row = mcp_infra.get_collection_row_by_id(7)
    assert row is not None and row["name"] == L


def test_an_engine_of_today_with_no_ids_still_primes_by_name(monkeypatch):
    from nexus import mcp_infra  # noqa: PLC0415

    rows = [{k: v for k, v in LIVE_STATS.items() if k != "collection_id"}]
    mcp_infra.prime_collections_cache(rows)
    assert mcp_infra.get_collection_row(L, refresh=False)["content_type"] == "code"
    assert mcp_infra.get_collection_row_by_id(7) is None


# ---- nx collection list / info ----------------------------------------------------------------------------------------------


def _list(monkeypatch, listed: list[dict], rows: dict, *args: str) -> str:
    import nexus.commands.collection as coll  # noqa: PLC0415

    monkeypatch.setattr(coll, "_t3", lambda: SimpleNamespace(list_collections=lambda strict=False: listed))
    monkeypatch.setattr(coll, "_catalog_collection_rows", lambda: (rows, ""))
    out = CliRunner().invoke(main, ["collection", "list", *args])
    assert out.exit_code == 0, out.output
    return out.output


def _entry(stats: dict) -> dict:
    keep = ("name", "count", "stored_count", "collection_id", "superseded_by", "superseded_by_id")
    return {k: v for k, v in stats.items() if k in keep}


def _registry(*stats: dict) -> dict:
    return {s["collection_id"]: {**{k: v for k, v in s.items() if k not in ("dim", "count", "stored_count")}} for s in stats}


def test_list_prints_both_rows_of_a_shared_label_each_with_its_own_id(monkeypatch):
    out = _list(monkeypatch, [_entry(LIVE_STATS), _entry(DEAD_STATS)], _registry(LIVE_STATS, DEAD_STATS))
    lines = [ln for ln in out.splitlines() if ln.startswith(L)]
    assert len(lines) == 2, out
    assert any(" 7 " in ln and "live" in ln and "superseded" not in ln for ln in lines), out
    dead_line = next(ln for ln in lines if " 3 " in ln)
    assert "no successor" in dead_line and NO_SUCC not in dead_line, "the marker is a marker, never printed as a successor label"
    assert "superseded->" not in dead_line


def test_list_hides_an_empty_tombstone_unless_all_but_never_its_live_namesake(monkeypatch):
    empty_dead = {**DEAD_STATS, "stored_count": 0}
    out = _list(monkeypatch, [_entry(LIVE_STATS), _entry(empty_dead)], _registry(LIVE_STATS, empty_dead))
    assert len([ln for ln in out.splitlines() if ln.startswith(L)]) == 1
    out_all = _list(monkeypatch, [_entry(LIVE_STATS), _entry(empty_dead)], _registry(LIVE_STATS, empty_dead), "--all")
    assert len([ln for ln in out_all.splitlines() if ln.startswith(L)]) == 2


def test_list_of_an_engine_of_today_is_unchanged(monkeypatch):
    new, old = "docs__new__bge-base-en-v15-768__v1", "docs__old__bge-base-en-v15-768__v1"
    listed = [{"name": new, "count": 3, "stored_count": 3}, {"name": old, "count": 0, "stored_count": 2}]
    rows = {new: {"name": new, "superseded_by": "", "lifecycle_state": "live"}, old: {"name": old, "superseded_by": new, "lifecycle_state": "live"}}
    out = _list(monkeypatch, listed, rows)
    assert f"superseded->{new}" in next(ln for ln in out.splitlines() if ln.startswith(old))


def test_info_resolves_a_shared_label_to_its_live_row_and_prints_its_id(monkeypatch):
    import nexus.commands.collection as coll  # noqa: PLC0415

    listed = [_entry(DEAD_STATS), _entry(LIVE_STATS)]
    monkeypatch.setattr(coll, "_t3", lambda: SimpleNamespace(list_collections=lambda strict=False: listed))
    monkeypatch.setattr(coll, "_catalog_collection_rows", lambda: (_registry(LIVE_STATS, DEAD_STATS), ""))
    monkeypatch.setattr(coll, "_latest_document_indexed_at", lambda name: "never")
    out = CliRunner().invoke(main, ["collection", "info", L])
    assert out.exit_code == 0, out.output
    assert "Chunks:      5" in out.output, "the live row's chunks, not the tombstone's"
    assert "ID:" in out.output and " 7" in out.output.split("ID:")[1].splitlines()[0]


def test_info_of_a_label_with_only_a_no_successor_tombstone_says_so(monkeypatch):
    import nexus.commands.collection as coll  # noqa: PLC0415

    monkeypatch.setattr(coll, "_t3", lambda: SimpleNamespace(list_collections=lambda strict=False: []))
    monkeypatch.setattr(coll, "_catalog_collection_rows", lambda: (_registry(DEAD_STATS), ""))
    out = CliRunner().invoke(main, ["collection", "info", L])
    assert out.exit_code != 0
    assert "retired" in out.output and "no successor" in out.output and f"renamed to {NO_SUCC}" not in out.output, out.output


# ---- the two name sets -------------------------------------------------------------------------------------------------------


def test_the_taxonomy_projection_keeps_a_live_label_that_a_tombstone_shares(monkeypatch):
    from nexus.commands.taxonomy_cmd import _without_superseded  # noqa: PLC0415

    gone = "code__gone__bge-base-en-v15-768__v1"
    rows = [
        {"name": L, "collection_id": 7, "superseded_by": ""},
        {"name": L, "collection_id": 3, "superseded_by": NO_SUCC, "superseded_by_id": 3},
        {"name": SUCC, "collection_id": 9, "superseded_by": ""},
        {"name": gone, "collection_id": 4, "superseded_by": SUCC, "superseded_by_id": 9},
    ]
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda: SimpleNamespace(list_collections=lambda: rows))
    assert _without_superseded([L, SUCC, gone]) == [L, SUCC]


def test_the_collections_drift_check_flags_a_live_label_a_tombstone_shares(monkeypatch):
    """A label held by a live row and a tombstone is not a retired label: a live collection that is absent from T3 is drift."""
    from unittest.mock import patch  # noqa: PLC0415

    from nexus.commands.catalog_cmds.doctor import _run_collections_drift  # noqa: PLC0415
    from nexus.db.collection_state import CollectionState  # noqa: PLC0415

    rows = [{"name": L, "collection_id": 7, "superseded_by": ""},
            {"name": L, "collection_id": 3, "superseded_by": NO_SUCC, "superseded_by_id": 3}]
    cat = SimpleNamespace(list_collections=lambda: rows, distinct_doc_collections=lambda: [])
    with patch("nexus.db.make_t3", return_value=SimpleNamespace(list_collections=lambda: [])), \
         patch("nexus.commands.catalog._get_catalog", return_value=cat), \
         patch("nexus.db.collection_state.probe_collection_state", return_value=CollectionState.ABSENT):
        report = _run_collections_drift()
    assert report["projection_not_in_t3"] == [L]


# ---- the other name-keyed maps ----------------------------------------------------------------------------------------------


def test_registry_rows_by_name_prefers_the_live_row_of_a_label():
    from nexus.db.rows.lifecycle import registry_rows_by_name  # noqa: PLC0415

    cat = SimpleNamespace(list_collections=lambda: [
        {"name": L, "collection_id": 7, "superseded_by": ""},
        {"name": L, "collection_id": 3, "superseded_by": NO_SUCC, "superseded_by_id": 3},
    ])
    assert registry_rows_by_name(cat)[L]["collection_id"] == 7


def test_the_recovery_bundle_reads_the_live_row_of_a_shared_label():
    from nexus.catalog.recovery_bundle import _registry_rows  # noqa: PLC0415

    reader = SimpleNamespace(list_collections=lambda: [
        {"name": L, "collection_id": 7, "superseded_by": ""},
        {"name": L, "collection_id": 3, "superseded_by": NO_SUCC, "superseded_by_id": 3},
    ])
    assert _registry_rows(reader)[L]["collection_id"] == 7


def test_the_shape_facts_join_a_label_to_its_live_row_and_its_live_chunks():
    from nexus.collection_shape import gather_facts  # noqa: PLC0415

    catalog = [{"name": L, "collection_id": 7, "superseded_by": "", "content_type": "code", "owner_id": "shared",
                "embedding_model": "bge-base-en-v15-768"},
               {"name": L, "collection_id": 3, "superseded_by": NO_SUCC, "superseded_by_id": 3, "content_type": "code", "owner_id": "shared",
                "embedding_model": "bge-base-en-v15-768"}]
    stats = [{"name": L, "collection_id": 7, "stored_count": 5, "count": 5, "dim": 768},
             {"name": L, "collection_id": 3, "stored_count": 3, "count": 0, "superseded_by": NO_SUCC}]
    (fact,) = gather_facts(catalog_rows=catalog, stats_rows=stats, doc_counts={})
    assert fact.superseded_by == "" and fact.chunk_count == 5


# ---- delete, re-embed and the other readers of superseded_by -----------------------------------------------------------------


def test_delete_reads_a_marker_row_as_retired_with_no_live_successor():
    from nexus.catalog.engine_writes.collection_delete import _is_live, _live_successor  # noqa: PLC0415

    dead = {"name": L, "collection_id": 3, "superseded_by": NO_SUCC, "superseded_by_id": 3, "lifecycle_state": "live"}
    live = {"name": L, "collection_id": 7, "superseded_by": "", "lifecycle_state": "live"}
    assert not _is_live(dead) and _is_live(live)
    assert _live_successor([dead, live], dead) is None, "the marker names no row; the row's own id is no successor"


def test_delete_finds_the_successor_by_the_id_a_listing_carries():
    from nexus.catalog.engine_writes.collection_delete import _live_successor  # noqa: PLC0415

    succ = {"name": SUCC, "collection_id": 9, "superseded_by": "", "lifecycle_state": "live"}
    old = {"name": "code__old__x__v1", "collection_id": 2, "superseded_by": SUCC, "superseded_by_id": 9, "lifecycle_state": "live"}
    assert _live_successor([old, succ], old) is succ


def test_a_row_naming_the_marker_is_superseded_to_every_released_predicate():
    from nexus.corpus import _superseded_successor  # noqa: PLC0415
    from nexus.db.http_vector_client import is_live_collection_row  # noqa: PLC0415
    from nexus.reembed_job import is_superseded  # noqa: PLC0415

    dead = {"name": L, "collection_id": 3, "superseded_by": NO_SUCC, "superseded_by_id": 3, "lifecycle_state": "live"}
    assert not is_live_collection_row(dead) and is_superseded(dead)
    assert _superseded_successor(dead) != "", "a write to it is refused as a write to a retired name"


# ---- printed text and the re-embed re-entry rule ---------------------------------------------------------------------------


def test_a_write_refused_for_the_marker_says_the_name_has_no_successor():
    from nexus.collection_errors import SupersededCollectionWriteError  # noqa: PLC0415

    msg = str(SupersededCollectionWriteError(L, NO_SUCC))
    assert "no successor" in msg and f"Write to {NO_SUCC!r}" not in msg and f"superseded by {NO_SUCC!r}" not in msg, msg
    # a real successor is named as before
    assert f"superseded by {SUCC!r}" in str(SupersededCollectionWriteError(L, SUCC))


def test_a_kept_source_whose_target_is_gone_is_still_a_reentry_candidate_under_the_marker():
    """The engine says the marker where it said the dead target's label. The re-entry listing then still reports the source and why the
    target cannot take it (not registered), instead of dropping it silently."""
    from nexus.reembed_job import candidates  # noqa: PLC0415

    src, tgt = "docs__src__bge-base-en-v15-768__v1", "docs__tgt__bge-base-en-v15-768__v1"
    job = {"job_id": "j1", "state": "done", "disposition": "kept_tombstoned", "source_collection": src, "target_collection": tgt}
    row = {"name": src, "collection_id": 4, "superseded_by": NO_SUCC, "superseded_by_id": 4, "lifecycle_state": "live"}
    got = candidates([row], {}, [job], live_docs=lambda s: 0, all_docs=lambda s: 0)
    assert [e.job["job_id"] for e, _why in got.skipped_reentries] == ["j1"]
    assert "not registered" in got.skipped_reentries[0][1]
    # a live target that is not the row's successor is not it, whatever the text says
    tgt_row = {"name": tgt, "collection_id": 5, "superseded_by": "", "lifecycle_state": "live"}
    got = candidates([row, tgt_row], {}, [job], live_docs=lambda s: 0, all_docs=lambda s: 0)
    assert got.reentries == [] and got.skipped_reentries == []


def test_delete_treats_a_row_with_only_a_successor_id_as_retired():
    from nexus.catalog.engine_writes.collection_delete import _is_live  # noqa: PLC0415

    assert not _is_live({"name": L, "superseded_by_id": 9, "lifecycle_state": "live"})


# ---- released-client compatibility (the client is released before label reuse) ------------------------------------------------


def _released_is_live_collection_row(row):
    """``is_live_collection_row`` as ``v8.6.0`` ships it (src/nexus/db/http_vector_client.py:3379-3392), copied, not imported."""
    if not isinstance(row, dict):
        return True
    if row.get("superseded_by"):
        return False
    return row.get("lifecycle_state", "live") == "live"


def _released_is_superseded(row):
    """``reembed_job.is_superseded`` as ``v8.6.0`` ships it (src/nexus/reembed_job.py:150-151)."""
    return bool(row.get("superseded_by"))


def _released_delete_is_live(row):
    """``collection_delete._is_live`` as ``v8.6.0`` ships it (src/nexus/catalog/engine_writes/collection_delete.py:177-179)."""
    return not row.get("superseded_by") and row.get("lifecycle_state") != "retired"


def _released_superseded_successor(row):
    """``corpus._superseded_successor`` as ``v8.6.0`` ships it (src/nexus/corpus.py:1921-1927): non-empty means a write is refused."""
    if not isinstance(row, dict):
        return ""
    successor = row.get("superseded_by")
    return successor if isinstance(successor, str) else ""


def test_a_released_client_reads_the_marker_row_as_not_live_everywhere_it_decides_liveness():
    """Ledger L3. The engine now sends ``superseded_by`` = ``retired_no_successor`` where it sent the dead successor's label. A client that
    has never heard of the marker decides liveness on whether ``superseded_by`` is non-empty, and the marker is non-empty: routing leaves
    the row out, re-embed ``--all`` reads it as superseded, a delete does not take it for a successor, a write to it is refused. The same
    four decisions on a LIVE row come out the other way (the control: the predicates are not constant)."""
    dead = {"name": L, "collection_id": 3, "lifecycle_state": "live", "superseded_by": NO_SUCC, "superseded_by_id": 3}
    live = {"name": L, "collection_id": 7, "lifecycle_state": "live", "superseded_by": "", "superseded_by_id": None}
    assert _released_is_live_collection_row(dead) is False and _released_is_live_collection_row(live) is True
    assert _released_is_superseded(dead) is True and _released_is_superseded(live) is False
    assert _released_delete_is_live(dead) is False and _released_delete_is_live(live) is True
    assert _released_superseded_successor(dead) != "" and _released_superseded_successor(live) == ""


def test_the_current_client_decides_the_same_four_things_the_same_way_on_both_rows():
    from nexus.catalog.engine_writes.collection_delete import _is_live  # noqa: PLC0415
    from nexus.corpus import _superseded_successor  # noqa: PLC0415
    from nexus.db.http_vector_client import is_live_collection_row  # noqa: PLC0415
    from nexus.reembed_job import is_superseded  # noqa: PLC0415

    dead = {"name": L, "collection_id": 3, "lifecycle_state": "live", "superseded_by": NO_SUCC, "superseded_by_id": 3}
    live = {"name": L, "collection_id": 7, "lifecycle_state": "live", "superseded_by": "", "superseded_by_id": None}
    for row in (dead, live):
        assert is_live_collection_row(row) is _released_is_live_collection_row(row)
        assert is_superseded(row) is _released_is_superseded(row)
        assert _is_live(row) is _released_delete_is_live(row)
        assert bool(_superseded_successor(row)) is bool(_released_superseded_successor(row))


# ---- the one released-client difference: re-embed --all, --skip and the skipped-re-entry line (ledger L3) ---------------------


def _released_is_superseded_row(row):
    return bool(row.get("superseded_by"))


def _released_pick_row(rows_by_name, name, *, superseded_by=None):
    """``reembed_job.pick_row`` as ``v8.6.0`` ships it (src/nexus/reembed_job.py:194-211), copied, not imported."""
    found = rows_by_name.get(name)
    if found is None:
        return None
    candidates_ = [found] if isinstance(found, dict) else list(found)
    if superseded_by is not None:
        for r in candidates_:
            if r.get("superseded_by") == superseded_by:
                return r
    for r in candidates_:
        if not _released_is_superseded_row(r):
            return r
    return candidates_[0] if candidates_ else None


def _released_reentry_candidates(jobs, rows_by_name, live_docs, all_docs):
    """``reembed_job.reentry_candidates`` as ``v8.6.0`` ships it (src/nexus/reembed_job.py:252-283), copied, not imported: the source
    row must be superseded BY THE JOB'S TARGET, by text equality."""
    jobs = list(jobs)
    locked = {j["source_collection"] for j in jobs if j.get("state") in ("planned", "running", "paused", "cutover", "failed")}
    newest: dict[str, dict] = {}
    for job in jobs:
        newest.setdefault(str(job.get("source_collection")), job)
    out = []
    for source, job in newest.items():
        if job.get("state") != "done" or job.get("disposition") != "kept_tombstoned" or source in locked:
            continue
        row = _released_pick_row(rows_by_name, source, superseded_by=job.get("target_collection"))
        if row is None or row.get("superseded_by") != job.get("target_collection"):
            continue
        if live_docs(source) > 0:
            out.append((job, row, "running"))
        elif all_docs(source) == 0:
            out.append((job, row, "cutover"))
    return out


def test_a_released_reentry_listing_loses_a_kept_source_whose_target_was_deleted_when_the_engine_sends_the_marker():
    """THE released-client difference of L3, pinned. A kept source whose target was deleted: the engine used to send the dead target's
    label as ``superseded_by``; now it sends the marker. v8.6.0's ``re-embed --all`` matches the row's text with the job's target, so under
    the marker it no longer lists the source: its ``--skip SRC`` is refused ("not one of --all's candidates", the candidate set is built
    from the re-entries) and its "not re-entered ... nx collection delete SRC" remedy line is not printed. The current client matches the
    marker when the job's target has no live row, so it still lists the source, and still skips it as not re-enterable."""
    from nexus.reembed_job import candidates  # noqa: PLC0415

    src, tgt = "docs__src__bge-base-en-v15-768__v1", "docs__tgt__bge-base-en-v15-768__v1"
    job = {"job_id": "j1", "state": "done", "disposition": "kept_tombstoned", "source_collection": src, "target_collection": tgt}
    by_label = {"superseded_by": tgt, "superseded_by_id": 4}
    by_marker = {"superseded_by": NO_SUCC, "superseded_by_id": 4}
    base = {"name": src, "collection_id": 4, "lifecycle_state": "live"}
    nothing = lambda s: 0  # noqa: E731 — the source holds no document: a cutover re-entry

    for text_row, listed in ((by_label, True), (by_marker, False)):
        row = {**base, **text_row}
        released = _released_reentry_candidates([job], {src: row}, nothing, nothing)
        assert (len(released) == 1) is listed, (text_row, released)
    # the current client lists the source under BOTH texts, and says the re-entry cannot run (the target is not registered)
    for text_row in (by_label, by_marker):
        found = candidates([{**base, **text_row}], {}, [job], nothing, nothing)
        assert [e.job["job_id"] for e, _why in found.skipped_reentries] == ["j1"], text_row
        assert "not registered" in found.skipped_reentries[0][1]
