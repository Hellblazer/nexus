# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-138 T2 (nexus-troas): rename-cascade vs complete_aspect race regression suite.

The RENAME_LOCK fix (T1.1 + T1.2) must hold against a concurrently-running cascade, with
exact assertions (== N, never >= N).

* complete_aspect holds RENAME_LOCK across its document_aspects upsert and its return, so a
  cascade cannot interleave between them (TestCompleteAspectCascadeAtomicity).
* A cascade ordered before complete_aspect leaves document_aspects drifted under the stale
  OLD name. That is the known residue, locked in as a known state
  (TestGap3StaleCollectionResidue).

The aspect queue table and its claim, mark and count verbs left with the table (nexus-hbnml),
and the queue scenarios went with them.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest

from tests._catalog_fixture_ops import register_real_doc_id


pytestmark = pytest.mark.t2_tenant

# hygiene-001-1 (nexus-tk070.p6a follow-on): document_aspects.doc_id carries a REAL FK to
# catalog_documents(tenant_id, tumbler) via the engine's POST /v1/aspects/upsert 400 -- see the
# identical cache in tests/test_document_aspects_store.py for the full
# rationale. One real registration per test, memoized on the test's
# freshly-minted NX_SERVICE_TOKEN. The subject here is the RENAME_LOCK race, not
# attribution, so the doc is a real one rather than a special-cased exemption.
_doc_id_cache: dict[str, str] = {}


def _shared_doc_id() -> str:
    key = os.environ.get("NX_SERVICE_TOKEN", "")
    if key not in _doc_id_cache:
        _doc_id_cache[key] = register_real_doc_id()
    return _doc_id_cache[key]


# ── helpers ──────────────────────────────────────────────────────────────────


def _make_db(db_path: Path) -> "T2Database":
    """Open a T2Database. The conftest sets ``_DEFAULT_RUN_MIGRATIONS = True``
    session-wide, so the cascade's full schema (incl. taxonomy
    ``source_collection``) is present."""
    from nexus.db.t2 import T2Database
    return T2Database(db_path)


def _aspect_fields(collection: str, source_path: str) -> dict[str, Any]:
    """Minimal ``dataclasses.asdict(AspectRecord)``-shaped dict for
    ``complete_aspect``."""
    return {
        "collection": collection,
        "source_path": source_path,
        "problem_formulation": "p",
        "proposed_method": None,
        "experimental_datasets": [],
        "experimental_baselines": [],
        "experimental_results": None,
        "extras": {},
        "confidence": 0.9,
        "extracted_at": "2026-01-01T00:00:00+00:00",
        "model_version": "test-model",
        "extractor_name": "test",
        "source_uri": None,
        "doc_id": _shared_doc_id(),
        "salient_sentences": [],
    }


def _aspect_presence(db_path: Path, old: str, new: str, src: str) -> tuple[bool, bool]:
    """(row under OLD?, row under NEW?) via the PUBLIC ``document_aspects.get``
    keyed read — substrate-neutral (RDR-155 P4b P0a'). ``(collection,
    source_path)`` is the store's unique key, so presence is exact-count 1.

    A fresh open is required on the sqlite leg: the cascade commits on its own
    dedicated connection, and an already-open reader may hold a stale WAL
    snapshot (test_collection_rename.py precedent).
    """
    with _make_db(db_path) as v:
        return (
            v.document_aspects.get(old, src) is not None,
            v.document_aspects.get(new, src) is not None,
        )


_OLD = "knowledge__old"
_NEW = "knowledge__new"
_SRC = "doc.md"


def _register(*names: str) -> None:
    """Register the collections in the registry. A fresh store has latched gate 3 (RDR-229 P4.0), so a document_aspects row follows its
    collection's id and the registry is where a rename starts."""
    import nexus.corpus as corpus
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    with HttpCatalogClient() as cat:
        for name in names:
            cat.register_collection(name, **corpus.collection_registration_kwargs(name))


def _rename_in_registry(old: str, new: str) -> None:
    """The registry renames the label first; the T2 cascade after it is then the no-op that checks the label moved (409
    ``rename_not_in_registry`` when it has not, test_collection_rename.py TestDocumentAspectsRename)."""
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    with HttpCatalogClient() as cat:
        cat.rename_collection_cascade(old, new)


# ── Scenario 2a: complete_aspect's two writes are never split by a cascade ────


class TestCompleteAspectCascadeAtomicity:
    """Scenario 2 (Gap 3 — the actual fix guarantee).

    ``complete_aspect`` holds RENAME_LOCK across its ``document_aspects.upsert`` and its
    return, so a cascade cannot interleave between them. When ``complete_aspect`` runs
    (before the cascade), ``document_aspects`` lands under exactly one collection.
    """

    def test_a_row_written_before_the_rename_is_read_under_the_new_label(
        self, tmp_path: Path
    ) -> None:
        """Deterministic ordering: complete_aspect fully, then the rename.

        RDR-229 P4.0: the row follows the collection id, so the REGISTRY rename alone puts it under NEW and nothing under OLD;
        the T2 cascade that follows is a no-op check that re-homes nothing (it 409s if the registry has not moved). This
        test therefore pins the registry rename's effect on a row already written, and that the cascade after it is harmless
        and reports 0 rows per table; it cannot tell a broken T2 cascade from a working one, because there is no data
        for a cascade to move any more.
        """
        db_path = tmp_path / "memory.db"
        db = _make_db(db_path)
        try:
            _register(_OLD)
            db.complete_aspect(_aspect_fields(_OLD, _SRC))
            _rename_in_registry(_OLD, _NEW)
            moved = db.rename_collection_cascade(old=_OLD, new=_NEW)
        finally:
            db.close()

        assert not any(moved.values()), f"the cascade re-homed rows after the registry rename: {moved}"
        da_old, da_new = _aspect_presence(db_path, _OLD, _NEW, _SRC)
        assert not da_old, "document_aspects drifted: row left under OLD"
        assert da_new, "extraction not preserved under NEW"


    def test_cascade_blocked_mid_complete_aspect_then_consistent(
        self, tmp_path: Path
    ) -> None:
        """A cascade cannot acquire RENAME_LOCK while complete_aspect holds it.

        Instrument ``document_aspects.upsert`` to pause AFTER the upsert, while
        complete_aspect still holds the lock. A cascade thread that tries to run during
        that window must block (cannot split the call). After release, the final state
        is the clean complete-before-cascade outcome: document_aspects under NEW.
        """
        db_path = tmp_path / "memory.db"
        db = _make_db(db_path)
        try:
            _register(_OLD)

            mid_call = threading.Event()
            may_proceed = threading.Event()
            cascade_blocked: list[bool] = []
            original_upsert = db.document_aspects.upsert

            def slow_upsert(record: Any) -> Any:
                result = original_upsert(record)
                mid_call.set()
                may_proceed.wait(timeout=5.0)
                return result

            db.document_aspects.upsert = slow_upsert  # type: ignore[method-assign]

            def run_complete() -> None:
                db.complete_aspect(_aspect_fields(_OLD, _SRC))

            tc = threading.Thread(target=run_complete, daemon=True)
            tc.start()
            assert mid_call.wait(timeout=5.0), "complete_aspect never reached upsert"

            # Cascade attempts to acquire RENAME_LOCK while complete_aspect holds it.
            def run_cascade() -> None:
                got = db.RENAME_LOCK.acquire(blocking=True, timeout=0.2)
                cascade_blocked.append(not got)
                if got:
                    db.RENAME_LOCK.release()

            tcasc = threading.Thread(target=run_cascade, daemon=True)
            tcasc.start()
            tcasc.join(timeout=2.0)

            may_proceed.set()
            tc.join(timeout=5.0)
            db.document_aspects.upsert = original_upsert  # type: ignore[method-assign]

            assert cascade_blocked == [True], (
                "cascade acquired RENAME_LOCK mid-complete_aspect — the "
                "upsert and return were splittable (Gap 3 open)"
            )

            # complete_aspect ran fully; now run the (previously blocked) cascade.
            _rename_in_registry(_OLD, _NEW)
            db.rename_collection_cascade(old=_OLD, new=_NEW)
        finally:
            db.close()

        da_old, da_new = _aspect_presence(db_path, _OLD, _NEW, _SRC)
        assert (not da_old) and da_new, (
            f"document_aspects inconsistent: old={da_old} new={da_new}"
        )


# ── Scenario 2b: a write that names the collection by a label a rename has freed ────


def _registry_id(label: str) -> int:
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    with HttpCatalogClient() as cat:
        row = cat.get_collection(label)
    assert row is not None and isinstance(row["collection_id"], int), row
    return row["collection_id"]


def _registry_has(label: str) -> bool:
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    with HttpCatalogClient() as cat:
        return cat.get_collection(label) is not None


# conformant names: the engine refuses to register the freed label beside the renamed collection of the same tuple
_FREED = "knowledge__nx138t-freed__bge-base-en-v15-768__v1"
_RENAMED = "knowledge__nx138t-freed__bge-base-en-v15-768__v2"
_FREED2 = "knowledge__nx138t-freedb__bge-base-en-v15-768__v1"
_RENAMED2 = "knowledge__nx138t-freedb__bge-base-en-v15-768__v2"


class TestWriteAfterTheLabelIsFreed:
    """RDR-229 P3.7 / P4.0. A rename on a store that has latched gate 3 renames the registry row in place and frees the old
    label. A writer that read the label BEFORE the rename (an extraction under way, ``nx enrich aspects``) used to write it
    after: the client registered the freed label again and the write drifted under a ghost collection (the residue this class
    once locked in as accepted). Now such a write either names the collection by the registry id it read when its work started
    and lands in the renamed collection, or names the freed label and is refused. Neither re-registers the label. (The names are
    conformant: a legacy name has no tuple to conflict, so the engine takes the freed label as a new collection.)"""

    def test_a_write_after_a_rename_follows_the_id_or_is_refused_and_never_registers_the_freed_label(self, tmp_path: Path) -> None:
        import httpx

        from nexus.collection_errors import LabelReservedError

        db_path = tmp_path / "memory.db"
        db = _make_db(db_path)
        try:
            # by the id read before the rename: the row lands in the renamed collection
            _register(_FREED)
            collection_id = _registry_id(_FREED)
            _rename_in_registry(_FREED, _RENAMED)
            assert db.complete_aspect(_aspect_fields(_FREED, _SRC), collection_id=collection_id) is True
            by_id = _aspect_presence(db_path, _FREED, _RENAMED, _SRC)
            assert not _registry_has(_FREED), "the freed label was registered again"

            # by the freed label: refused, and nothing is registered or written
            _register(_FREED2)
            _rename_in_registry(_FREED2, _RENAMED2)
            with pytest.raises((httpx.HTTPStatusError, LabelReservedError)):
                db.complete_aspect(_aspect_fields(_FREED2, _SRC))
            by_label = _aspect_presence(db_path, _FREED2, _RENAMED2, _SRC)
            assert not _registry_has(_FREED2), "the freed label was registered again"
        finally:
            db.close()

        assert by_id == (False, True), f"the write did not follow the collection: (old, new)={by_id}"
        assert by_label == (False, False), f"a refused write left a row: (old, new)={by_label}"


# ── Hardening (T4 test-validator follow-ups) ──────────────────────────────────


class _TrackingRLock:
    """RLock wrapper recording acquire calls (for negative-structural gates)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.acquire_count = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        result = self._lock.acquire(blocking=blocking, timeout=timeout)
        if result:
            self.acquire_count += 1
        return result

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> "_TrackingRLock":
        self.acquire()
        return self

    def __exit__(self, *_: Any) -> None:
        self.release()


class TestReadOnlyMethodsDoNotSerialize:
    """Negative-structural gate: the census read must NOT acquire rename_lock.

    tuple_counts holds no lock; it reads the engine's aspects census. This gate catches a
    future refactor that promotes a reader into a rename-serialized participant
    (test-validator gap, 2026-05-29).
    """

    def test_read_only_methods_omit_rename_lock(self, tmp_path: Path) -> None:
        db = _make_db(tmp_path / "memory.db")
        try:
            tracking = _TrackingRLock()
            db.aspect_queue.rename_lock = tracking  # type: ignore[assignment]

            db.aspect_queue.tuple_counts()

            assert tracking.acquire_count == 0, (
                "a read-only queue method acquired rename_lock — reads must "
                "stay unblocked while a cascade holds the lock"
            )
        finally:
            db.close()


class TestCompleteAspectReleasesLockOnError:
    """complete_aspect must release RENAME_LOCK even when a write raises
    between the upsert and the return.

    The ``with self.RENAME_LOCK:`` block guarantees release on exception
    (Python semantics), but a future refactor to manual acquire/release could
    leak the lock and wedge every subsequent rename + queue mutator. This
    locks the release-on-error contract (test-validator gap, 2026-05-29).
    """

    def test_lock_released_after_upsert_raises(self, tmp_path: Path) -> None:
        db = _make_db(tmp_path / "memory.db")
        try:

            def boom(_record: Any) -> Any:
                raise RuntimeError("upsert exploded")

            db.document_aspects.upsert = boom  # type: ignore[method-assign]

            with pytest.raises(RuntimeError, match="upsert exploded"):
                db.complete_aspect(_aspect_fields(_FREED, _SRC))

            # Lock must be free — a leaked lock would wedge all renames.
            got = db.RENAME_LOCK.acquire(blocking=False)
            assert got, "RENAME_LOCK leaked after complete_aspect raised"
            db.RENAME_LOCK.release()
        finally:
            db.close()
