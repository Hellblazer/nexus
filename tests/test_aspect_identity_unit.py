# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The pure rules of ``nexus.aspect_identity`` and their wiring, with no tenant and no engine (nexus-bocft).

The substrate scenarios live in ``test_enrich_aspects.py`` and ``test_aspect_persist_claim_fence.py``
(folded into tests that already mint a tenant). This file is what a substrate test cannot show:

* ``keep_order`` orders by INSTANT. The engine returns ``extracted_at`` as fixed-width UTC text, so on the
  real substrate string order equals instant order and a revert to string order would pass; synthetic rows
  with mixed offsets and fraction widths are what pin it. VACUITY: with ``_stamp`` reverted to the raw
  string, ``test_keep_order_is_by_instant_not_by_string`` fails on the offset, offset-east and fraction cases, as do the tie and unparseable cases.
* ``complete_aspect`` removes the stray BEFORE the ack, and an ack that raises still leaves the sweep done.
  The engine now replaces siblings in its own upsert, so on the substrate the stray is gone whatever the
  client does; a stand-in store is the only way to see the client's bridge. VACUITY: with the sweep moved
  below the ack, ``test_the_stray_is_removed_before_the_ack_and_a_failing_ack_does_not_skip_it`` fails.
* ``aspects-duplicates`` refuses an unknown collection, reports what it examined and skips a group whose
  rows changed since the plan.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from nexus.aspect_identity import (
    AspectCoverage,
    drop_stale_siblings,
    group_unchanged,
    keep_order,
    plan_duplicates,
    probe_before_write,
)

COLL = "knowledge__delos"


@dataclass
class Row:
    """An aspect row as the store returns it (only what the rules read)."""

    source_path: str
    extracted_at: str = "2026-11-28T10:00:00+00:00"
    doc_id: str = "1.1.1"
    collection: str = COLL
    confidence: float = 0.9
    model_version: str = "m"
    extractor_name: str = "x"


def _paths(rows: list[Row]) -> list[str]:
    return [r.source_path for r in rows]


# ── keep_order ────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "rows", "kept_first"),
    [
        # another UTC offset: 09:00-05:00 is 14:00Z, newer than 10:00Z though it sorts first as text
        ("offset", [Row("old", "2026-11-28T10:00:00+00:00"), Row("new", "2026-11-28T09:00:00-05:00")], "new"),
        # no fraction vs fraction: "…:00Z" sorts AFTER "…:00.5Z" as text (Z > '.'), but .5 s is the later instant
        ("fraction", [Row("whole", "2026-11-28T10:00:00Z"), Row("half", "2026-11-28T10:00:00.5Z")], "half"),
        # +01:00 against +00:00: 10:00+01:00 is 09:00Z, so 09:30Z is later, though "10:00..." sorts after "09:30..."
        ("offset-east", [Row("a", "2026-11-28T10:00:00+01:00"), Row("b", "2026-11-28T09:30:00+00:00")], "b"),
    ],
    ids=lambda v: v if isinstance(v, str) else None,
)
def test_keep_order_is_by_instant_not_by_string(name: str, rows: list[Row], kept_first: str) -> None:
    assert keep_order(rows)[0].source_path == kept_first, name
    assert keep_order(list(reversed(rows)))[0].source_path == kept_first, f"{name}: input order must not matter"


def test_keep_order_breaks_a_tie_by_source_path_ascending() -> None:
    same_instant = [
        Row("m", "2026-11-28T10:00:00+00:00"),
        Row("b", "2026-11-28T05:00:00-05:00"),   # the same instant, another offset
        Row("a", "2026-11-28T10:00:00Z"),        # and again
    ]
    assert _paths(keep_order(same_instant)) == ["a", "b", "m"]
    assert _paths(keep_order(list(reversed(same_instant)))) == ["a", "b", "m"]


def test_an_unparseable_extracted_at_sorts_oldest_and_never_raises() -> None:
    rows = [Row("junk", "not a date"), Row("real", "2026-11-28T10:00:00+00:00"), Row("empty", "")]
    assert _paths(keep_order(rows))[0] == "real"


def test_plan_duplicates_groups_only_documents_with_two_or_more_rows() -> None:
    rows = [
        Row("p1", doc_id="1.1.1", extracted_at="2026-11-28T10:00:00+00:00"),
        Row("p2", doc_id="1.1.1", extracted_at="2026-11-28T11:00:00+00:00"),
        Row("solo", doc_id="1.1.2"),
        Row("x", doc_id="1.1.3", extracted_at="2026-11-28T10:00:00+00:00"),
        Row("y", doc_id="1.1.3", extracted_at="2026-11-28T10:00:00+00:00"),
    ]
    groups = plan_duplicates(rows)
    assert [(g.doc_id, g.keep.source_path, _paths(list(g.drop))) for g in groups] == [
        ("1.1.1", "p2", ["p1"]),
        ("1.1.3", "x", ["y"]),
    ]


# ── AspectCoverage ───────────────────────────────────────────────────────────────────


def test_a_row_covers_the_entry_whose_tumbler_is_its_doc_id_and_no_other() -> None:
    rows = [Row("a" * 64, doc_id="1.1.1"), Row("/p.pdf", doc_id="1.1.2")]
    cov = AspectCoverage(rows)
    entry = lambda t, title="t", file_path="": SimpleNamespace(tumbler=t, title=title, file_path=file_path)  # noqa: E731
    assert cov.covers(entry("1.1.1"))
    assert not cov.covers(entry("1.1.3", title="a" * 64)), "a path or hash that matches a source_path is NOT coverage"
    assert cov.row_count == 2
    assert cov.orphans(rows + [Row("ghost", doc_id="9.9.9")], [entry("1.1.1"), entry("1.1.2")]) == ["ghost"]


# ── the client bridge ────────────────────────────────────────────────────────────────


class FakeAspects:
    """The slice of HttpDocumentAspectsStore the bridge uses, over a dict keyed (collection, source_path).

    ``order`` is what ``get_by_doc_id`` answers first: ``newest`` (the ordering engine) or ``oldest``
    (an engine with no order: here, insertion order, the first row written)."""

    def __init__(self, rows: list[Row], *, order: str = "newest") -> None:
        self.rows = {(r.collection, r.source_path): r for r in rows}
        self.order = order
        self.calls: list[str] = []
        self.fail_delete = False
        self.upsert_result = True

    def get_by_doc_id(self, doc_id: str) -> Row | None:
        self.calls.append("get_by_doc_id")
        mine = [r for r in self.rows.values() if r.doc_id == doc_id]
        if not mine:
            return None
        return keep_order(mine)[0] if self.order == "newest" else mine[0]

    def get(self, collection: str, source_path: str) -> Row | None:
        return self.rows.get((collection, source_path))

    def delete(self, collection: str, source_path: str) -> int:
        self.calls.append(f"delete:{source_path}")
        if self.fail_delete:
            raise RuntimeError("engine unreachable")
        return 1 if self.rows.pop((collection, source_path), None) else 0

    def upsert(self, record: Any, **_kw: Any) -> bool:
        self.calls.append("upsert")
        if self.upsert_result:
            self.rows[(record.collection, record.source_path)] = Row(
                record.source_path, record.extracted_at, record.doc_id, record.collection,
            )
        return self.upsert_result

    def list_by_collection(self, collection: str, limit: int | None = None, offset: int = 0) -> list[Row]:
        self.calls.append("list_by_collection")
        return [r for (c, _), r in sorted(self.rows.items()) if c == collection]


def test_probe_names_the_stray_only_when_the_document_holds_another_path_in_the_collection() -> None:
    store = FakeAspects([Row("hash", doc_id="1.1.1")])
    assert probe_before_write(store, "1.1.1", COLL, "/new.pdf") == "hash"
    assert probe_before_write(store, "1.1.1", COLL, "hash") is None, "the same path is an overwrite, not a stray"
    assert probe_before_write(store, "1.1.2", COLL, "/new.pdf") is None, "a first extraction has nothing to probe"
    assert probe_before_write(store, "1.1.1", "knowledge__other", "/new.pdf") is None, "another collection is not swept"
    assert probe_before_write(store, "", COLL, "/new.pdf") is None


def test_a_failed_probe_is_read_as_no_stray_and_never_raises() -> None:
    class Boom(FakeAspects):
        def get_by_doc_id(self, doc_id: str) -> Row | None:
            raise RuntimeError("engine unreachable")

    assert probe_before_write(Boom([]), "1.1.1", COLL, "/p") is None


def test_the_sweep_deletes_the_stray_directly_and_never_pages_the_collection() -> None:
    store = FakeAspects([Row("hash", doc_id="1.1.1"), Row("/new.pdf", "2026-11-28T11:00:00+00:00", doc_id="1.1.1")])
    record = SimpleNamespace(collection=COLL, doc_id="1.1.1", source_path="/new.pdf")
    assert drop_stale_siblings(store, record, "hash") == ["hash"]
    assert sorted(p for _, p in store.rows) == ["/new.pdf"]
    assert "list_by_collection" not in store.calls, "the old sweep paged the whole collection under RENAME_LOCK"


def test_on_an_engine_with_no_order_a_second_stray_is_removed_by_the_bounded_reprobe() -> None:
    store = FakeAspects(
        [Row("s1", doc_id="1.1.1"), Row("s2", doc_id="1.1.1"), Row("/new.pdf", doc_id="1.1.1")], order="oldest",
    )
    record = SimpleNamespace(collection=COLL, doc_id="1.1.1", source_path="/new.pdf")
    assert sorted(drop_stale_siblings(store, record, "s1")) == ["s1", "s2"]
    assert sorted(p for _, p in store.rows) == ["/new.pdf"]


def test_a_failing_delete_is_logged_not_raised() -> None:
    store = FakeAspects([Row("hash", doc_id="1.1.1")])
    store.fail_delete = True
    record = SimpleNamespace(collection=COLL, doc_id="1.1.1", source_path="/new.pdf")
    assert drop_stale_siblings(store, record, "hash") == []


def _t2(store: FakeAspects, ack: Any) -> SimpleNamespace:
    """A stand-in for the T2Database complete_aspect reads: the lock, the aspects store, the tuple ack."""
    return SimpleNamespace(
        RENAME_LOCK=threading.RLock(), document_aspects=store, tuples=SimpleNamespace(ack=ack),
    )


def _fields(source_path: str, doc_id: str = "1.1.1") -> dict[str, Any]:
    return {
        "collection": COLL, "source_path": source_path, "problem_formulation": "pf", "proposed_method": None,
        "experimental_datasets": [], "experimental_baselines": [], "experimental_results": None, "extras": {},
        "confidence": 0.9, "extracted_at": "2026-11-28T12:00:00+00:00", "model_version": "m",
        "extractor_name": "x", "source_uri": None, "doc_id": doc_id, "salient_sentences": [],
    }


def test_the_stray_is_removed_before_the_ack_and_a_failing_ack_does_not_skip_it() -> None:
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred: heavy import, kept out of collection
    from nexus.db.t2.http_tuple_store import ClaimNotFoundError  # noqa: PLC0415 — deferred: heavy import

    store = FakeAspects([Row("hash", doc_id="1.1.1")])
    seen_at_ack: list[list[str]] = []

    def ack(claim_id: str, claimant: str) -> None:
        seen_at_ack.append(sorted(p for _, p in store.rows))
        raise ClaimNotFoundError(claim_id)   # the claim lapsed between the write and the ack

    with pytest.raises(ClaimNotFoundError):
        T2Database.complete_aspect(_t2(store, ack), _fields("/new.pdf"), claim_id="c1", claimant="W:0")
    assert seen_at_ack == [["/new.pdf"]], "the sweep ran before the ack"
    assert sorted(p for _, p in store.rows) == ["/new.pdf"], "the stray is gone although the ack raised"


def test_no_sweep_when_the_write_was_refused_or_there_was_no_stray() -> None:
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    refused = FakeAspects([Row("hash", doc_id="1.1.1")])
    refused.upsert_result = False
    assert T2Database.complete_aspect(_t2(refused, lambda *a: None), _fields("/new.pdf")) is False
    assert sorted(p for _, p in refused.rows) == ["hash"], "a refused write removes nothing"

    fresh = FakeAspects([])
    assert T2Database.complete_aspect(_t2(fresh, lambda *a: None), _fields("/new.pdf")) is True
    assert not [c for c in fresh.calls if c.startswith("delete") or c == "list_by_collection"]


# ── group_unchanged and the aspects-duplicates verb ──────────────────────────────────


def _planted() -> FakeAspects:
    return FakeAspects([
        Row("old-hash", "2026-11-28T10:00:00+00:00", doc_id="1.1.1"),
        Row("/new.pdf", "2026-11-28T11:00:00+00:00", doc_id="1.1.1"),
        Row("solo", doc_id="1.1.2"),
    ])


def test_group_unchanged_notices_a_replaced_kept_row_and_a_changed_dropped_row() -> None:
    store = _planted()
    (group,) = plan_duplicates(list(store.rows.values()))
    assert group_unchanged(store, group) is True
    # a worker wrote the document under a third path since the plan: the kept row is gone
    del store.rows[(COLL, "/new.pdf")]
    assert group_unchanged(store, group) is False
    # a dropped row was rewritten since the plan
    store = _planted()
    (group,) = plan_duplicates(list(store.rows.values()))
    store.rows[(COLL, "old-hash")] = replace(store.rows[(COLL, "old-hash")], extracted_at="2026-11-28T12:30:00+00:00")
    assert group_unchanged(store, group) is False


@pytest.fixture()
def verb(monkeypatch: pytest.MonkeyPatch):
    """`nx enrich aspects-duplicates` over a stand-in store; returns (invoke, store, catalog_collections)."""
    import nexus.commands.enrich as enrich_mod  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    store = _planted()
    known = [COLL]
    monkeypatch.setattr(enrich_mod, "_aspect_scan_collections", lambda: list(known))
    monkeypatch.setattr("nexus.mcp_infra.t2_index_write", lambda fn: fn(SimpleNamespace(document_aspects=store)))

    def invoke(*args: str):
        return CliRunner().invoke(enrich_mod.enrich, ["aspects-duplicates", *args])

    return invoke, store, known


def test_the_verb_refuses_a_collection_the_catalog_does_not_know(verb) -> None:
    invoke, store, _ = verb
    result = invoke("--collection", "knowledge__typo", "--json")
    assert result.exit_code != 0, result.output
    assert "No catalog rows in 'knowledge__typo'" in result.output
    assert "duplicates" not in result.output, "a refusal is not a clean report"
    assert sorted(p for _, p in store.rows) == ["/new.pdf", "old-hash", "solo"]


def test_the_report_says_what_it_examined(verb) -> None:
    invoke, _, known = verb
    out = json.loads(invoke("--json").stdout)
    assert out["examined"] == {"collections": 1, "rows": 3}
    text = invoke().output
    assert "Examined 3 aspect row(s) in 1 collection(s)." in text and "1 document(s) hold more than one" in text
    known.clear()   # a catalog with no collection: still says so, with a zero
    assert "Examined 0 aspect row(s) in 0 collection(s)." in invoke().output


def test_apply_skips_and_names_a_group_whose_rows_changed_since_the_plan(verb, monkeypatch: pytest.MonkeyPatch) -> None:
    invoke, store, _ = verb
    import nexus.aspect_identity as ai  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    real_plan = ai.plan_duplicates

    def plan_then_a_worker_writes(rows, **kw):
        groups = real_plan(rows, **kw)
        # between the plan and the delete a worker replaced the document's rows
        store.rows.pop((COLL, "/new.pdf"))
        store.rows[(COLL, "/newest.pdf")] = Row("/newest.pdf", "2026-11-28T13:00:00+00:00", doc_id="1.1.1")
        return groups

    monkeypatch.setattr(ai, "plan_duplicates", plan_then_a_worker_writes)
    result = invoke("--collection", COLL, "--apply")
    assert result.exit_code == 0, result.output
    assert f"Skipped {COLL} 1.1.1" in result.output and "changed since the plan" in result.output
    assert "Deleted" not in result.output.replace("Deleted 0", "")
    assert sorted(p for _, p in store.rows) == ["/newest.pdf", "old-hash", "solo"], "nothing was deleted from the stale plan"


def test_apply_deletes_the_dropped_rows_of_an_unchanged_group(verb) -> None:
    invoke, store, _ = verb
    result = invoke("--collection", COLL, "--apply")
    assert result.exit_code == 0, result.output
    assert f"Deleted {COLL} 1.1.1 old-hash" in result.output
    assert sorted(p for _, p in store.rows) == ["/new.pdf", "solo"]


class IdKeyedAspects(FakeAspects):
    """An engine that reads and deletes a collection by its id (gate 3): the collection's current name reaches every row of it,
    whatever label the row itself still holds after a one-row rename, and a retired label reaches nothing."""

    def __init__(self, rows: list[Row], *, current: str) -> None:
        super().__init__(rows)
        self.current = current

    def list_by_collection(self, collection: str, limit: int | None = None, offset: int = 0) -> list[Row]:
        return sorted(self.rows.values(), key=lambda r: r.source_path) if collection == self.current else []

    def get(self, collection: str, source_path: str) -> Row | None:
        return next((r for r in self.rows.values() if r.source_path == source_path), None) if collection == self.current else None

    def delete(self, collection: str, source_path: str) -> int:
        if collection != self.current:
            return 0
        key = next((k for k, r in self.rows.items() if r.source_path == source_path), None)
        return 1 if key is not None and self.rows.pop(key) else 0


def test_a_group_is_named_and_cleared_by_the_name_the_rows_were_read_under(monkeypatch: pytest.MonkeyPatch) -> None:
    """nexus-8ps97: after a one-row rename a row can still hold the old label. The engine's unique index counts it under the
    collection id, so the verb must plan it and delete it through the current name; a group named by its kept row's stale label
    would be skipped ("rows changed") forever."""
    import nexus.commands.enrich as enrich_mod  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    store = IdKeyedAspects([
        Row("old-hash", "2026-11-28T10:00:00+00:00", doc_id="1.1.1", collection="knowledge__old-label"),
        Row("/new.pdf", "2026-11-28T11:00:00+00:00", doc_id="1.1.1", collection="knowledge__old-label"),
    ], current=COLL)
    monkeypatch.setattr(enrich_mod, "_aspect_scan_collections", lambda: [COLL])
    monkeypatch.setattr("nexus.mcp_infra.t2_index_write", lambda fn: fn(SimpleNamespace(document_aspects=store)))
    report = json.loads(CliRunner().invoke(enrich_mod.enrich, ["aspects-duplicates", "--json"]).stdout)
    assert [g["collection"] for g in report["duplicates"]] == [COLL], "named by the name it was read under"
    result = CliRunner().invoke(enrich_mod.enrich, ["aspects-duplicates", "--apply"])
    assert result.exit_code == 0, result.output
    assert f"Deleted {COLL} 1.1.1 old-hash" in result.output and "Skipped" not in result.output
    assert [r.source_path for r in store.rows.values()] == ["/new.pdf"]


def test_the_scan_covers_every_registry_collection_not_only_those_with_a_live_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """nexus-8ps97: a collection whose documents are all trashed holds aspect rows the unique index counts."""
    import nexus.commands.enrich as enrich_mod  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    class Catalog:
        def distinct_doc_collections(self) -> list[str]:
            return ["knowledge__live"]

        def list_collections(self) -> list[dict]:
            return [{"name": "knowledge__live"}, {"name": "knowledge__trashed-only"}, {"name": ""}]

    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda: Catalog())
    assert enrich_mod._aspect_scan_collections() == ["knowledge__live", "knowledge__trashed-only"]


def test_two_collections_holding_the_same_rows_each_plan_their_own_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    """nexus-8ps97: a row is identified with its collection. Two collections that hold an identical (document, path, instant) triple
    are two sets of rows; keying the already-read rows without the collection made the second one look one row short and its real
    duplicate was never planned."""
    import nexus.commands.enrich as enrich_mod  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    other = "knowledge__other"
    rows = [
        Row("old-hash", "2026-11-28T10:00:00+00:00", doc_id="1.1.1", collection=c)
        for c in (COLL, other)
    ] + [
        Row("/new.pdf", "2026-11-28T11:00:00+00:00", doc_id="1.1.1", collection=c)
        for c in (COLL, other)
    ]
    store = FakeAspects(rows)
    monkeypatch.setattr(enrich_mod, "_aspect_scan_collections", lambda: [COLL, other])
    monkeypatch.setattr("nexus.mcp_infra.t2_index_write", lambda fn: fn(SimpleNamespace(document_aspects=store)))
    report = json.loads(CliRunner().invoke(enrich_mod.enrich, ["aspects-duplicates", "--json"]).stdout)
    assert sorted(g["collection"] for g in report["duplicates"]) == [COLL, other]
    assert report["examined"] == {"collections": 2, "rows": 4}


def test_a_collection_the_engine_cannot_read_is_named_and_counted_the_same_in_both_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    """nexus-8ps97: a retired registry row (404/409/410) is skipped, and the human and JSON reports agree on how many collections were
    read and name the one that was not."""
    import httpx  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    import nexus.commands.enrich as enrich_mod  # noqa: PLC0415 — deferred: heavy import, kept out of collection

    retired = "knowledge__retired"

    class Retired(FakeAspects):
        def list_by_collection(self, collection: str, limit: int | None = None, offset: int = 0) -> list[Row]:
            if collection == retired:
                raise httpx.HTTPStatusError(
                    "retired", request=httpx.Request("GET", "http://engine"), response=httpx.Response(409))
            return super().list_by_collection(collection, limit, offset)

    store = Retired(_planted().rows.values())
    monkeypatch.setattr(enrich_mod, "_aspect_scan_collections", lambda: [COLL, retired])
    monkeypatch.setattr("nexus.mcp_infra.t2_index_write", lambda fn: fn(SimpleNamespace(document_aspects=store)))
    report = json.loads(CliRunner().invoke(enrich_mod.enrich, ["aspects-duplicates", "--json"]).stdout)
    assert report["examined"] == {"collections": 1, "rows": 3} and report["unreadable_collections"] == [retired]
    text = CliRunner().invoke(enrich_mod.enrich, ["aspects-duplicates"]).output
    assert "in 1 collection(s)." in text, "the human count is the JSON count"
    assert f"Could not read 1 collection(s): {retired}." in text
