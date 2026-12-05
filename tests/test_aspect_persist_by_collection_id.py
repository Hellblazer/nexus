# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-229 P4.0 (nexus-p2m1x.34): the aspect worker's persist goes by the collection's registry id.

A fresh store has latched gate 3, so a rename is the one-row rename and leaves no retired row behind. A claimed task
that names the old label, written by label, registers that label again and the engine refuses it ("both live for the
tuple"), which the worker counted as an attempt. The write by id lands in the renamed collection. The end-to-end journey is
``test_aspect_worker_tuples.py`` scenario 10; these are the seams it rests on, with no tenant:

* the store's fenced upsert names the collection by ``collection_id`` and carries no label, and registers nothing;
* without an id it is the write by label it always was;
* the registry read answers ``None`` for every shape that is not an integer id, and never raises.
"""
from __future__ import annotations

from typing import Any

import pytest

from nexus.aspect_worker_tuples import registry_collection_id
from nexus.db.t2.http_document_aspects_store import HttpDocumentAspectsStore
from nexus.db.t2.records import AspectRecord


def _record() -> AspectRecord:
    return AspectRecord(
        collection="knowledge__old", source_path="/a.md", problem_formulation="p", proposed_method=None,
        experimental_datasets=[], experimental_baselines=[], experimental_results=None, extras={}, confidence=0.9,
        extracted_at="2026-12-05T00:00:00+00:00", model_version="m", extractor_name="e", source_uri=None,
        doc_id="1.1.1", salient_sentences=[],
    )


class _Wire:
    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.registered: list[str] = []

    def store(self, monkeypatch: pytest.MonkeyPatch) -> HttpDocumentAspectsStore:
        store = object.__new__(HttpDocumentAspectsStore)
        monkeypatch.setattr(store, "_post", lambda path, body: self.posts.append((path, body)) or {"written": True}, raising=False)
        monkeypatch.setattr(
            "nexus.corpus.write_with_registration_retry",
            lambda name, fn, registrar=None: self.registered.append(name) or fn(),
        )
        return store


def test_a_fenced_upsert_with_an_id_names_the_collection_by_it_and_registers_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = _Wire()
    assert wire.store(monkeypatch).upsert(_record(), claim_id="c1", claimant="w1", collection_id=42) is True
    [(path, body)] = wire.posts
    assert path == "/upsert"
    assert body["collection_id"] == 42 and "collection" not in body, "the engine refuses a body that names the collection twice"
    assert (body["claim_id"], body["claimant"]) == ("c1", "w1")
    assert wire.registered == [], "the old label is never registered again"


@pytest.mark.parametrize("claim", [{"claim_id": "c1", "claimant": "w1"}, {}], ids=["fenced, no id", "unfenced, no id"])
def test_without_an_id_the_write_goes_by_label_and_registers_it(monkeypatch: pytest.MonkeyPatch, claim: dict[str, str]) -> None:
    wire = _Wire()
    wire.store(monkeypatch).upsert(_record(), **claim)
    [(_, body)] = wire.posts
    assert body["collection"] == "knowledge__old" and "collection_id" not in body
    assert wire.registered == ["knowledge__old"]


def test_an_unfenced_upsert_with_an_id_goes_by_the_id_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """``nx enrich aspects`` and every claim-less writer reads the id as its work starts and writes by it (RDR-229 P4.0)."""
    wire = _Wire()
    wire.store(monkeypatch).upsert(_record(), collection_id=42)
    [(_, body)] = wire.posts
    assert body["collection_id"] == 42 and "collection" not in body and "claim_id" not in body
    assert wire.registered == []


class _Reader:
    def __init__(self, row: Any = None, raises: bool = False) -> None:
        self._row, self._raises = row, raises

    def get_collection(self, name: str) -> Any:
        if self._raises:
            raise RuntimeError("registry unreachable")
        return self._row


@pytest.mark.parametrize(
    ("reader", "expected"),
    [
        (_Reader({"name": "x", "collection_id": 7}), 7),
        (_Reader({"name": "x", "collection_id": None}), None),
        (_Reader({"name": "x", "collection_id": True}), None),
        (_Reader({"name": "x", "collection_id": "7"}), None),
        (_Reader(None), None),
        (_Reader(raises=True), None),
        (object(), None),
        (None, None),
    ],
    ids=["id", "engine sends none", "bool", "string", "unregistered", "read fails", "no get_collection", "no reader"],
)
def test_the_registry_read_answers_an_integer_id_or_none(
    monkeypatch: pytest.MonkeyPatch, reader: Any, expected: int | None,
) -> None:
    monkeypatch.setattr("nexus.aspect_worker._resolve_catalog_reader", lambda: reader)
    assert registry_collection_id("knowledge__x") == expected


def test_a_failing_registry_read_warns_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """A registry that cannot answer is worth one WARNING line, not one per claim (every claim of a batch asks)."""
    import nexus.aspect_worker_tuples as tuples

    events: list[str] = []
    monkeypatch.setattr(tuples, "_id_read_failure_logged", False)
    monkeypatch.setattr(tuples._log, "warning", lambda event, **kw: events.append("warning"))
    monkeypatch.setattr(tuples._log, "debug", lambda event, **kw: events.append("debug"))
    monkeypatch.setattr("nexus.aspect_worker._resolve_catalog_reader", lambda: _Reader(raises=True))
    for _ in range(3):
        assert registry_collection_id("knowledge__x") is None
    assert events == ["warning", "debug", "debug"]


def test_a_batch_reads_the_registry_once_per_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from nexus import aspect_worker_tuples as tuples

    reads: list[str] = []
    side = object.__new__(tuples.TupleQueueSide)
    side._collection_id_for = lambda label: reads.append(label) or 5
    side._batch_ids = {}
    side._held_lock = threading.Lock()
    side._held = {}
    monkeypatch.setattr(tuples, "placed_on_another_host", lambda *a: False)

    class _Row:
        id = "t"
        attempts = 0
        body = '{"collection": "knowledge__a", "source_path": "/p", "doc_id": "1.1.1", "content_hash": "h"}'

    claims = [side._hold(slot, f"w{slot}", (_Row(), f"c{slot}")) for slot in range(3)]
    assert [c.collection_id for c in claims] == [5, 5, 5]
    assert reads == ["knowledge__a"]


def test_the_uri_backfill_writes_by_the_collection_id_read_once_for_the_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    """``nx enrich aspects-backfill-uri --apply`` repairs rows through the same id path as the extraction verb (RDR-229 P4.0)."""
    from click.testing import CliRunner

    from nexus.commands.enrich import enrich

    writes: list[dict[str, Any]] = []

    class _Aspects:
        def list_by_collection(self, coll: str) -> list[AspectRecord]:
            return [_record()]

        def upsert(self, record: AspectRecord, **kw: Any) -> bool:
            writes.append(kw)
            return True

    class _Db:
        document_aspects = _Aspects()

        def __enter__(self) -> "_Db":
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

    reads: list[str] = []
    monkeypatch.setattr("nexus.aspect_readers.is_file_routed_collection", lambda *a, **k: False)  # the registry row lookup, no engine here
    monkeypatch.setattr("nexus.db.t2.T2Database", lambda path: _Db())
    monkeypatch.setattr("nexus.commands._helpers.default_db_path", lambda: "unused")
    monkeypatch.setattr("nexus.aspect_worker_tuples.registry_collection_id", lambda label: reads.append(label) or 9)
    result = CliRunner().invoke(enrich, ["aspects-backfill-uri", "--collection", "knowledge__old", "--apply", "--json"])
    assert result.exit_code == 0, result.output
    assert writes == [{"collection_id": 9}], result.output
    assert reads == ["knowledge__old"]


def test_the_registry_outage_warning_is_re_armed_by_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """warn, debug, an answer, then a second outage warns again: a process that lives for weeks does not stay silent about the next one."""
    import nexus.aspect_worker_tuples as tuples

    events: list[str] = []
    monkeypatch.setattr(tuples, "_id_read_failure_logged", False)
    monkeypatch.setattr(tuples._log, "warning", lambda event, **kw: events.append("warning"))
    monkeypatch.setattr(tuples._log, "debug", lambda event, **kw: events.append("debug"))
    for reader in (_Reader(raises=True), _Reader(raises=True), _Reader({"collection_id": 3}), _Reader(raises=True)):
        monkeypatch.setattr("nexus.aspect_worker._resolve_catalog_reader", lambda r=reader: r)
        registry_collection_id("knowledge__x")
    assert events == ["warning", "debug", "warning"]
