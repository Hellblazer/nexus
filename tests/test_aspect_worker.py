# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-089 follow-up (nexus-qeo8): async aspect-extraction worker.

The worker drains the ``aspects`` tuple queue, calls
``extract_aspects``, and writes results to ``document_aspects``.
The hook ``aspect_extraction_enqueue_hook`` is registered as a
``post_document_hook`` and writes one queue row per fired document
(microsecond-scale; ingest is unblocked).

Worker contract:

* Single worker per process (singleton, lazy-started).
* Daemon thread; dies with the process — durable queue absorbs
  process death.
* Polls every ``poll_interval`` seconds.
* On extract success → ``document_aspects`` upsert, task acked
  (consumed).
* On extract returning ``None`` (unsupported collection) → task acked
  (drop silently).
* On extract returning a null-fields record (extractor's internal
  3-retry budget exhausted) → ``document_aspects`` upsert with
  null fields, task acked. The extractor already retried;
  the worker must NOT retry again.
* On uncaught exception in the worker body (T2 failure, programming
  bug) → task nacked on the retry ladder, dead at the cap. Dead tasks
  are revived with ``nx aspects requeue-failed``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus.db.t2 import T2Database

from tests._catalog_fixture_ops import register_real_doc_id
from tests._module_seam import module_time
from tests._settle import FakeClock, settle

pytestmark = pytest.mark.usefixtures("named_collection_rows")  # RDR-229 P2.9: prefix-named fixtures get a catalog row

# hygiene-001-1 (nexus-tk070.p6a follow-on): document_aspects.doc_id (and,
# since the same turn, aspect_extraction_queue.doc_id via the engine's
# POST /v1/aspects/queue/enqueue[+_many] 400) now require a doc_id naming a
# REAL catalog_documents row -- see the identical cache in
# tests/test_document_aspects_store.py for the full rationale. One real
# registration per test, memoized on the test's freshly-minted
# NX_SERVICE_TOKEN.
_doc_id_cache: dict[str, str] = {}


def _shared_doc_id() -> str:
    key = os.environ.get("NX_SERVICE_TOKEN", "")
    if key not in _doc_id_cache:
        _doc_id_cache[key] = register_real_doc_id()
    return _doc_id_cache[key]


@pytest.fixture(autouse=True)
def _reset_worker():
    """Tear down the worker singleton between tests so each test sees
    a fresh module state.
    """
    from nexus.aspect_worker import reset_worker_for_tests

    reset_worker_for_tests()
    yield
    reset_worker_for_tests()


@pytest.fixture(autouse=True)
def _isolate_t2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point the indexer's T2 write paths at a tmp_path-scoped DB so worker
    and test share the same SQLite file.

    RDR-128 P1 (kg8sj): the enqueue hook now routes through
    ``t2_index_write`` (daemon-or-direct), so isolate that too — here it
    writes directly to the tmp DB. The daemon-routing half was covered by
    ``tests/test_rdr128_p1_index_write_routing.py``, deleted with the T2
    daemon's SQLite substrate in nexus-i711w. ``t2_ctx`` stays patched for
    the tests that open the queue directly.
    """
    import nexus.mcp_infra as infra

    db_path = tmp_path / "worker_t2.db"
    monkeypatch.setattr(infra, "t2_ctx", lambda: T2Database(db_path))

    def _direct_index_write(write_fn):  # noqa: ANN001
        # RDR-128 P3: t2_index_write returns write_fn's result so the
        # worker's routed poll can consume claim_batch's rows. Mirror that.
        with T2Database(db_path) as db:
            return write_fn(db)

    monkeypatch.setattr(infra, "t2_index_write", _direct_index_write)
    return db_path


# ── Worker drain happy path ──────────────────────────────────────────────────


class TestWorkerDrain:
    @pytest.mark.t2_tenant
    def test_worker_drains_pending_queue(self, _isolate_t2: Path) -> None:
        """A row enqueued before the worker starts is drained: the row
        is deleted from the queue and a document_aspects row exists."""
        from nexus.aspect_extractor import AspectRecord
        from nexus.aspect_worker import AspectExtractionWorker

        # Enqueue a row.
        with T2Database(_isolate_t2) as db:
            db.aspect_queue.enqueue(
                "knowledge__delos", "/p1.pdf", doc_id=_shared_doc_id()
            )

        def fake_extract(content, source_path, collection, **_kw):
            return AspectRecord(
                collection=collection,
                source_path=source_path,
                problem_formulation="P",
                proposed_method="M",
                experimental_datasets=["d1"],
                experimental_baselines=["b1"],
                experimental_results="R",
                extras={"venue": "V"},
                confidence=0.9,
                extracted_at="2026-04-26T00:00:00+00:00",
                model_version="claude-haiku-4-5-20251001",
                extractor_name="scholarly-paper-v1",
            )

        with patch("nexus.aspect_worker._extract_aspects", fake_extract):
            worker = AspectExtractionWorker(poll_interval=0.05)
            worker.start()
            try:
                _wait_until(
                    lambda: _queue_size(_isolate_t2) == 0,
                    timeout=_WAIT_S,
                )
            finally:
                worker.stop(timeout=5.0)

        with T2Database(_isolate_t2) as db:
            rec = db.document_aspects.get("knowledge__delos", "/p1.pdf")
        assert rec is not None
        assert rec.problem_formulation == "P"
        assert rec.proposed_method == "M"

    def test_queuerow_roundtrips_through_daemon_wire_shape(self) -> None:
        """The worker's poll normalises dict-shaped rows via
        ``QueueRow(**wire_dict)`` (``_run_loop``). The T2 daemon that
        originally produced the dict shape died with the SQLite substrate
        (nexus-i711w Stage 2 sub-stage B), but the normalisation path it
        pinned survives in the worker, so keep the round-trip pinned: a
        QueueRow field change must not silently break dict-shaped claims.
        QueueRow now lives in ``nexus.db.t2.records``."""
        import dataclasses

        from nexus.db.t2.records import QueueRow

        original = QueueRow(
            collection="knowledge__delos",
            source_path="/p1.pdf",
            content_hash="abc123",
            content="",
            retry_count=2,
            doc_id="1.2.3",
        )
        # The daemon wire protocol hands the client the dataclass's fields
        # as a plain dict; reconstruct exactly as the worker poll does.
        wire_dict = dataclasses.asdict(original)
        assert not isinstance(wire_dict, QueueRow)
        restored = QueueRow(**wire_dict)
        assert restored == original
        assert restored.collection == "knowledge__delos"
        assert restored.retry_count == 2
        assert restored.doc_id == "1.2.3"

    @pytest.mark.t2_tenant
    def test_worker_unsupported_collection_drops_silently(
        self,
        _isolate_t2: Path,
    ) -> None:
        """If extract_aspects returns ``None`` (unsupported collection
        OR transient failure), the worker still acks the task so it
        doesn't loop forever. No document_aspects row is
        written. Uses code__* — unsupported by design — to avoid
        coupling to whichever prefix is currently in the registry."""
        from nexus.aspect_worker import AspectExtractionWorker

        with T2Database(_isolate_t2) as db:
            db.aspect_queue.enqueue("code__nexus", "/p1.py", doc_id=_shared_doc_id())

        def fake_extract(content, source_path, collection, **_kw):
            return None  # unsupported collection

        with patch("nexus.aspect_worker._extract_aspects", fake_extract):
            worker = AspectExtractionWorker(poll_interval=0.05)
            worker.start()
            try:
                _wait_until(
                    lambda: _queue_size(_isolate_t2) == 0,
                    timeout=_WAIT_S,
                )
            finally:
                worker.stop(timeout=5.0)

        with T2Database(_isolate_t2) as db:
            rec = db.document_aspects.get("code__nexus", "/p1.py")
        assert rec is None

    @pytest.mark.t2_tenant
    def test_worker_null_confidence_record_dropped_without_retry(
        self,
        _isolate_t2: Path,
    ) -> None:
        """nexus-17wf: a null-fields record (the failure shape that
        the extractor's internal 3-retry budget produces) carries
        ``confidence=None``. The DocumentAspects upsert must DROP
        it (no row written) so downstream consumers don't treat
        a failed extraction as authoritative; the worker still
        marks the queue row done (no worker-level retry, since
        retrying would re-attempt 3 more times for no benefit).

        Pre-fix: the null record was persisted, polluting 16.6%
        of the table per 2026-05-08 prod probe. Reverting the
        confidence-floor check in DocumentAspects.upsert lands
        the row again and this test fails on the ``rec is None``
        assertion below.
        """
        from nexus.aspect_extractor import AspectRecord
        from nexus.aspect_worker import AspectExtractionWorker

        with T2Database(_isolate_t2) as db:
            db.aspect_queue.enqueue(
                "knowledge__delos", "/p1.pdf", doc_id=_shared_doc_id()
            )

        call_count = [0]

        def fake_extract(content, source_path, collection, **_kw):
            call_count[0] += 1
            return AspectRecord(
                collection=collection,
                source_path=source_path,
                problem_formulation=None,
                proposed_method=None,
                experimental_datasets=[],
                experimental_baselines=[],
                experimental_results=None,
                extras={},
                confidence=None,
                extracted_at="2026-04-26T00:00:00+00:00",
                model_version="claude-haiku-4-5-20251001",
                extractor_name="scholarly-paper-v1",
            )

        with patch("nexus.aspect_worker._extract_aspects", fake_extract):
            worker = AspectExtractionWorker(poll_interval=0.05)
            worker.start()
            try:
                _wait_until(
                    lambda: _queue_size(_isolate_t2) == 0,
                    timeout=_WAIT_S,
                )
            finally:
                worker.stop(timeout=5.0)

        # extract_aspects called exactly once — no worker-level retry.
        assert call_count[0] == 1
        # The null-confidence record must NOT be persisted (nexus-17wf).
        with T2Database(_isolate_t2) as db:
            rec = db.document_aspects.get("knowledge__delos", "/p1.pdf")
        assert rec is None, (
            "nexus-17wf: confidence=None record must be dropped at "
            "upsert (was committed pre-fix, polluting downstream "
            "consumers); reverting the floor check fails this assert"
        )


# ── Worker lifecycle ─────────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestWorkerLifecycle:
    def test_worker_stop_is_clean(self, _isolate_t2: Path) -> None:
        """``stop()`` signals the worker and joins quickly; no zombie
        threads."""
        from nexus.aspect_worker import AspectExtractionWorker

        worker = AspectExtractionWorker(poll_interval=0.05)
        worker.start()
        assert worker.is_running()
        worker.stop(timeout=2.0)
        assert not worker.is_running()

    def test_double_start_is_idempotent(self, _isolate_t2: Path) -> None:
        """Calling ``start()`` twice does not spawn two threads."""
        from nexus.aspect_worker import AspectExtractionWorker

        worker = AspectExtractionWorker(poll_interval=0.05)
        worker.start()
        thread_1 = worker._thread
        worker.start()
        thread_2 = worker._thread
        try:
            assert thread_1 is thread_2
        finally:
            worker.stop(timeout=2.0)

    def test_ensure_worker_started_lazy_singleton(
        self,
        _isolate_t2: Path,
    ) -> None:
        """``ensure_worker_started`` returns the same singleton across
        calls and starts it on first call."""
        from nexus.aspect_worker import (
            ensure_worker_started,
            get_worker,
            stop_worker,
        )

        try:
            assert get_worker() is None
            ensure_worker_started()
            w1 = get_worker()
            assert w1 is not None
            assert w1.is_running()
            ensure_worker_started()  # idempotent
            assert get_worker() is w1
        finally:
            stop_worker(timeout=2.0)


# ── Enqueue hook ─────────────────────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestEnqueueHook:
    def test_hook_enqueues_supported_collection(
        self,
        _isolate_t2: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The registered hook writes a pending row for knowledge__*
        collections.

        Patches out ``ensure_worker_started`` so the worker doesn't
        race the test thread and drain the row before the assertion
        can see it. Worker-side behaviour is covered by the
        ``TestWorkerDrain`` suite above."""
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)

        aspect_extraction_enqueue_hook(
            source_path="/p1.pdf",
            collection="knowledge__delos",
            content="some text",
            doc_id=_shared_doc_id(),
        )
        with T2Database(_isolate_t2) as db:
            rows = _aspect_tasks(db)
        assert len(rows) == 1
        assert rows[0].source_path == "/p1.pdf"
        assert rows[0].collection == "knowledge__delos"

    def test_hook_skips_unsupported_collection(
        self,
        _isolate_t2: Path,
    ) -> None:
        """Hook is a no-op for collections that have no extractor
        config — no queue row, no worker started, no T3 read.

        ``code__*`` is unsupported by design: aspect extraction
        targets prose claims (problem_formulation, proposed_method,
        etc.), which don't map to source-code AST chunks. After #377,
        ``docs__*`` is no longer the canonical 'unsupported' example
        — it routes to scholarly-paper-v1 like ``knowledge__*``.
        """
        from nexus.aspect_worker import (
            aspect_extraction_enqueue_hook,
            get_worker,
        )

        aspect_extraction_enqueue_hook(
            source_path="/p1.py",
            collection="code__nexus",
            content="def foo(): pass",
            doc_id=_shared_doc_id(),
        )
        with T2Database(_isolate_t2) as db:
            rows = _aspect_tasks(db)
        assert rows == []
        assert get_worker() is None  # no lazy start either


@pytest.mark.t2_tenant
class TestEnqueueHookWakeSignal:
    """nexus-59611 stage 2: the hook's enqueue path is the choke point
    every producer shares (MCP store_put / CLI ingest). A successful
    enqueue must signal the local wake; a failed one must not."""

    def test_successful_enqueue_signals_wake(
        self,
        _isolate_t2: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        monkeypatch.setattr(mod, "_resolve_catalog_reader", lambda: None)
        calls: list[None] = []
        monkeypatch.setattr(
            mod, "signal_aspect_wake", lambda *a, **k: calls.append(None)
        )

        aspect_extraction_enqueue_hook(
            source_path="/p1.pdf",
            collection="knowledge__delos",
            content="x",
            doc_id=_shared_doc_id(),
        )
        assert len(calls) == 1

    def test_failed_enqueue_does_not_signal_wake(
        self,
        _isolate_t2: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook
        from nexus.db.t2.http_aspect_queue import HttpAspectQueue

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        monkeypatch.setattr(mod, "_resolve_catalog_reader", lambda: None)

        def _boom(self, *a, **k):
            raise RuntimeError("enqueue boom")

        monkeypatch.setattr(HttpAspectQueue, "enqueue", _boom)
        calls: list[None] = []
        monkeypatch.setattr(
            mod, "signal_aspect_wake", lambda *a, **k: calls.append(None)
        )

        aspect_extraction_enqueue_hook(
            source_path="/p1.pdf",
            collection="knowledge__delos",
            content="x",
            doc_id=_shared_doc_id(),
        )
        assert calls == []


@pytest.mark.t2_tenant
class TestGap2SourcePathNormalization:
    """RDR-145 Phase 1 (P1.2, nexus-syga3): forward-only ``source_path``
    canonicalization in ``aspect_extraction_enqueue_hook``.

    The hook resolves a file-backed ``source_path`` against the catalog
    BEFORE writing the queue row. On a hit whose stored ``file_path`` is a
    cleaner relative form it canonicalizes; on a miss it leaves the path
    AS-IS and emits a loud ``aspect_source_path_uncanonical`` warning (the
    tripwire — it NEVER synthesizes a path, which would re-introduce the
    ``nexus-3e4s`` CWD-anchoring class). Note-backed rows (``source_path``
    is a 32-hex chash, not a filesystem path) are skipped entirely so the
    probe never false-warns on a correct chash.

    Forward-only: existing ``document_aspects`` rows are never touched (that
    is the one-time migration cleanup, RDR-145 Phase 2 / ``nexus-nx9nx``).
    """

    @staticmethod
    def _seed_catalog(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        collection: str,
        file_path: str,
        title: str,
    ) -> None:
        """Seed one document into the ACTIVE (service) catalog and inject
        the live reader into the hook via ``_resolve_catalog_reader``.

        nexus-i711w: the local ``Catalog`` this used to build is gone; the
        seed routes through the same service-only factories the hook reads
        with, so ``lookup_doc_id_by_collection_and_path`` and ``by_doc_id``
        still exercise production code, not a mock."""
        import hashlib

        import nexus.aspect_worker as mod
        from tests._catalog_fixture_ops import ActiveCatalog, active_reader

        repo_root = str(tmp_path / "repo")
        (tmp_path / "repo").mkdir()
        repo_hash = hashlib.sha256(repo_root.encode()).hexdigest()[:8]
        cat = ActiveCatalog()
        owner = cat.register_owner(
            "seed-repo",
            "repo",
            repo_hash=repo_hash,
            repo_root=repo_root,
        )
        cat.register(
            owner,
            title,
            content_type="paper",
            file_path=file_path,
            physical_collection=collection,
        )
        monkeypatch.setattr(mod, "_resolve_catalog_reader", active_reader)

    def test_resolving_absolute_path_normalizes_to_canonical_relative(
        self,
        _isolate_t2: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A file-backed absolute ``source_path`` that resolves to a catalog
        entry whose stored ``file_path`` is the relative canonical form is
        normalized to that relative form before the queue row is written.

        CONTRIVANCE NOTE: this registers the doc with ``title == abs_path`` so
        the catalog probe hits on its ``title = ?`` leg. The REAL Bucket-B
        contamination population does NOT have a title equal to its absolute
        path, so in production those rows MISS the probe and land in
        ``test_unresolved_path_left_as_is_and_warns`` (the warn branch is the
        realistic representative). This test exists to exercise the normalize
        branch through real Catalog/T2/SQL — it is a branch-coverage test, not
        evidence that normalization fires on real ingest."""
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        abs_path = "/Users/somebody/git/nexus-clone/papers/foo.md"
        self._seed_catalog(
            tmp_path,
            monkeypatch,
            collection="knowledge__delos",
            file_path="papers/foo.md",  # catalog canonical (relative)
            title=abs_path,  # contrived: resolver hits on title probe
        )
        aspect_extraction_enqueue_hook(
            source_path=abs_path,
            collection="knowledge__delos",
            content="x",
            doc_id=_shared_doc_id(),
        )
        with T2Database(_isolate_t2) as db:
            rows = _aspect_tasks(db)
        assert len(rows) == 1
        assert rows[0].source_path == "papers/foo.md"

    def test_unresolved_path_left_as_is_and_warns(
        self,
        _isolate_t2: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A file-backed ``source_path`` that does NOT resolve is left
        unchanged and a loud ``aspect_source_path_uncanonical`` warning is
        emitted (never silently rewritten to a guessed path)."""
        from structlog.testing import capture_logs

        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        self._seed_catalog(
            tmp_path,
            monkeypatch,
            collection="knowledge__delos",
            file_path="papers/known.md",
            title="papers/known.md",
        )
        stray = "/Users/nobody/git/nexus-ghost/papers/stray.md"
        with capture_logs() as cap:
            aspect_extraction_enqueue_hook(
                source_path=stray,
                collection="knowledge__delos",
                content="x",
                doc_id=_shared_doc_id(),
            )
        with T2Database(_isolate_t2) as db:
            rows = _aspect_tasks(db)
        assert len(rows) == 1
        assert rows[0].source_path == stray  # unchanged — never guessed
        assert any(
            e.get("event") == "aspect_source_path_uncanonical"
            and e.get("source_path") == stray
            and e.get("collection") == "knowledge__delos"
            for e in cap
        )

    def test_note_backed_chash_source_path_untouched_no_warn(
        self,
        _isolate_t2: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A note-backed row whose ``source_path`` is a 32-hex chash is left
        unchanged with NO uncanonical warning — chashes are not filesystem
        paths (RDR-172 owns note identity via ``doc_id``)."""
        from structlog.testing import capture_logs

        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        self._seed_catalog(
            tmp_path,
            monkeypatch,
            collection="knowledge__knowledge",
            file_path="",  # note-backed: no file_path
            title="A session note",
        )
        chash = "a" * 32
        with capture_logs() as cap:
            aspect_extraction_enqueue_hook(
                source_path=chash,
                collection="knowledge__knowledge",
                content="x",
                doc_id=_shared_doc_id(),
            )
        with T2Database(_isolate_t2) as db:
            rows = _aspect_tasks(db)
        assert len(rows) == 1
        assert rows[0].source_path == chash
        assert not any(e.get("event") == "aspect_source_path_uncanonical" for e in cap)

    def test_catalog_reader_unavailable_is_silent_noop(
        self,
        _isolate_t2: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """If the catalog reader cannot be built (raises), the hook degrades
        to a no-op: source_path unchanged, NO uncanonical warning (absence of
        a catalog is not an uncanonical path)."""
        from structlog.testing import capture_logs

        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)

        def _boom():
            raise RuntimeError("catalog unavailable")

        monkeypatch.setattr(mod, "_resolve_catalog_reader", _boom)
        path = "/Users/x/git/repo/papers/foo.md"
        with capture_logs() as cap:
            aspect_extraction_enqueue_hook(
                source_path=path,
                collection="knowledge__delos",
                content="x",
                doc_id=_shared_doc_id(),
            )
        with T2Database(_isolate_t2) as db:
            rows = _aspect_tasks(db)
        assert len(rows) == 1
        assert rows[0].source_path == path
        assert not any(e.get("event") == "aspect_source_path_uncanonical" for e in cap)

    def test_resolved_but_canonical_is_absolute_left_as_is(
        self,
        _isolate_t2: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A path that resolves but whose catalog file_path is itself absolute
        is NOT normalized (we only canonicalize toward a relative form) — and
        no uncanonical warning fires (it did resolve)."""
        from structlog.testing import capture_logs

        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        # Canonical file_path is absolute (but inside repo_root so it clears
        # the register-time cross-project guard); the stray probe resolves via
        # the title. canonical is absolute and DIFFERS -> the isabs leg blocks
        # normalization and the path is left as-is.
        abs_canonical = str(tmp_path / "repo" / "papers" / "canon.md")
        stray = "/Users/x/git/clone/papers/stray.md"
        self._seed_catalog(
            tmp_path,
            monkeypatch,
            collection="knowledge__delos",
            file_path=abs_canonical,
            title=stray,
        )
        with capture_logs() as cap:
            aspect_extraction_enqueue_hook(
                source_path=stray,
                collection="knowledge__delos",
                content="x",
                doc_id=_shared_doc_id(),
            )
        with T2Database(_isolate_t2) as db:
            rows = _aspect_tasks(db)
        assert len(rows) == 1
        assert rows[0].source_path == stray  # absolute canonical -> not normalized
        assert not any(e.get("event") == "aspect_source_path_uncanonical" for e in cap)


@pytest.mark.t2_tenant
class TestEnqueueFailureTripwire:
    """RDR-172 P2.1 (nexus-hlkvj): loudness tripwire on enqueue failure.

    ``aspect_extraction_enqueue_hook`` keeps the enqueue best-effort (never
    block ingest, RDR-089 P0.1), but that internal swallow also hides the
    failure from ``hook_registry``'s ``hook_failures`` recorder — the silent-
    total-failure class (RF-7, the nexus-ov0sw bug). The hook therefore
    persists its OWN ``hook_failures`` row inside the except block so CI /
    --fullstack can assert zero enqueue failures across an ingest E2E. The
    persist is itself best-effort: a telemetry-write failure never blocks
    ingest.
    """

    def test_enqueue_failure_records_hook_failures_row(
        self,
        _isolate_t2: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """NON-VACUITY (RF-7): a forced enqueue failure WRITES a structured
        hook_failures row keyed ``hook_name='aspect_extraction_enqueue_hook'``
        — the tripwire is proven to increment, not just assert-zero on green."""
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook
        from nexus.db.t2.http_aspect_queue import HttpAspectQueue
        from nexus.db.t2.http_telemetry_store import HttpTelemetryStore

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        monkeypatch.setattr(mod, "_resolve_catalog_reader", lambda: None)

        def _boom(self, *a, **k):
            raise RuntimeError("enqueue boom")

        # HttpAspectQueue is the only queue post-i711w; hook_failures has no
        # public read surface — force the boom on the HTTP class and capture
        # the tripwire persist via a spy (the write still goes through to the
        # engine so the persist path is exercised for real).
        monkeypatch.setattr(HttpAspectQueue, "enqueue", _boom)
        recorded: list[dict] = []
        real_record = HttpTelemetryStore.record_hook_failure

        def _spy(self, **kwargs):
            recorded.append(kwargs)
            return real_record(self, **kwargs)

        monkeypatch.setattr(HttpTelemetryStore, "record_hook_failure", _spy)

        aspect_extraction_enqueue_hook(
            source_path="/p1.pdf",
            collection="knowledge__delos",
            content="x",
            doc_id=_shared_doc_id(),
        )
        assert len(recorded) == 1
        doc_id = recorded[0]["doc_id"]
        coll = recorded[0]["collection"]
        hook_name = recorded[0]["hook_name"]
        error = recorded[0]["error"]
        chain = recorded[0]["chain"]
        assert doc_id == "/p1.pdf"
        assert coll == "knowledge__delos"
        assert hook_name == "aspect_extraction_enqueue_hook"
        assert "enqueue boom" in error
        assert chain == "document"

    def test_successful_enqueue_writes_no_hook_failures(
        self,
        _isolate_t2: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """ASSERT-ZERO baseline (the CI invariant): a normal enqueue writes a
        queue row and ZERO hook_failures rows."""
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        monkeypatch.setattr(mod, "_resolve_catalog_reader", lambda: None)

        from nexus.db.t2.http_telemetry_store import HttpTelemetryStore

        recorded: list[dict] = []
        real_record = HttpTelemetryStore.record_hook_failure

        def _spy(self, **kwargs):
            recorded.append(kwargs)
            return real_record(self, **kwargs)

        monkeypatch.setattr(HttpTelemetryStore, "record_hook_failure", _spy)

        aspect_extraction_enqueue_hook(
            source_path="/p1.pdf",
            collection="knowledge__delos",
            content="x",
            doc_id=_shared_doc_id(),
        )
        with T2Database(_isolate_t2) as db:
            pending = _aspect_tasks(db)
            # Service substrate: hook_failures has no public read surface
            # — the spy above proves zero tripwire persists fired
            # (RDR-155 P4b P0a' has_raw_access branch).
            failures = len(
                [
                    r
                    for r in recorded
                    if r.get("hook_name") == "aspect_extraction_enqueue_hook"
                ]
            )
        assert len(pending) == 1
        assert failures == 0

    def test_tripwire_persist_failure_never_blocks_ingest(
        self,
        _isolate_t2: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Best-effort: if BOTH the enqueue AND the tripwire persist raise, the
        hook still returns without propagating (ingest is never blocked)."""
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook
        from nexus.db.t2.http_aspect_queue import HttpAspectQueue
        from nexus.db.t2.http_telemetry_store import HttpTelemetryStore

        monkeypatch.setattr(mod, "ensure_worker_started", lambda: None)
        monkeypatch.setattr(mod, "_resolve_catalog_reader", lambda: None)

        def _boom(self, *a, **k):
            raise RuntimeError("enqueue boom")

        def _boom_telemetry(self, *a, **k):
            raise RuntimeError("telemetry down")

        monkeypatch.setattr(HttpAspectQueue, "enqueue", _boom)
        monkeypatch.setattr(HttpTelemetryStore, "record_hook_failure", _boom_telemetry)

        # Must not raise.
        aspect_extraction_enqueue_hook(
            source_path="/p1.pdf",
            collection="knowledge__delos",
            content="x",
            doc_id=_shared_doc_id(),
        )


# ── Helpers ──────────────────────────────────────────────────────────────────


#: How long a worker-loop assertion waits. It returns as soon as the predicate holds, so this bounds only a
#: genuine failure; 5 s was too tight for a worker making T2 HTTP round trips on a loaded 4-worker CI shard
#: (test_worker_uncaught_exception_marks_failed timed out on develop 5d6eb342d, shard 3).
_WAIT_S: float = 30.0


def _wait_until(predicate, timeout: float = _WAIT_S, poll: float = 0.05) -> None:
    """Poll ``predicate`` until True or raise."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(poll)
    raise AssertionError(f"predicate not satisfied within {timeout}s")


def _queue_size(db_path: Path) -> int:
    """Tuple tasks still available or claimed: 0 once the worker has consumed every
    task. A dead task is not counted; the drain tests never leave one behind."""
    with T2Database(db_path) as db:
        c = db.aspect_queue.tuple_counts()
    return c.available + c.claimed


def _aspect_tasks(db):  # noqa: ANN001, ANN202
    """The ``aspects`` tuple tasks, read WITHOUT claiming them (oldest first), as
    namespaces with the identity-body fields (collection, source_path, doc_id,
    content_hash)."""
    import json
    from types import SimpleNamespace

    from nexus.db.t2.http_aspect_queue import ASPECTS_KEYS, ASPECTS_SUBSPACE

    return [SimpleNamespace(**json.loads(r.body)) for r in db.tuples.rd(ASPECTS_SUBSPACE, ASPECTS_KEYS, n=300)]


def _claim_aspect_task(db):  # noqa: ANN001, ANN202
    """Claim the next ``aspects`` task, read its identity, then release the claim so
    the task stays queued (a claim left behind would leave the tenant non-empty).
    Returns None when the queue is empty."""
    import json
    from types import SimpleNamespace

    from nexus.db.t2.http_aspect_queue import ASPECTS_KEYS, ASPECTS_SUBSPACE

    got = db.tuples.inp(ASPECTS_SUBSPACE, ASPECTS_KEYS, claimant="test-claimant", lease_s=60)
    if got is None:
        return None
    row, claim_id = got
    db.tuples.release(claim_id, "test-claimant")
    return SimpleNamespace(**json.loads(row.body))


# ── Batch path (RDR-089 Phase D) ────────────────────────────────────────────


@pytest.mark.t2_tenant
class TestBatchPath:
    """Worker drains in batches when queue depth allows it."""

    def test_worker_uses_single_path_when_only_one_row(
        self,
        _isolate_t2: Path,
    ) -> None:
        """One enqueue, batch_size=5: worker's single-row path fires
        rather than the batch path (no overhead amortisation
        benefit for one paper)."""
        from nexus.aspect_extractor import AspectRecord
        from nexus.aspect_worker import AspectExtractionWorker

        # Enqueue directly to T2 (bypass the hook).
        with T2Database(_isolate_t2) as db:
            db.aspect_queue.enqueue(
                "knowledge__delos",
                "/p1.pdf",
                content="content 1",
                doc_id=_shared_doc_id(),
            )

        batch_calls: list[int] = []
        single_calls: list[str] = []

        def fake_batch(items, *_args, **_kwargs):
            batch_calls.append(len(items))
            raise AssertionError("batch path should not fire for 1 row")

        def fake_single(content, source_path, collection, **_kw):
            single_calls.append(source_path)
            return AspectRecord(
                collection=collection,
                source_path=source_path,
                problem_formulation="P",
                proposed_method="M",
                experimental_datasets=["d"],
                experimental_baselines=["b"],
                experimental_results="R",
                extras={},
                confidence=0.9,
                extracted_at="2026-04-26T00:00:00+00:00",
                model_version="claude-haiku-4-5-20251001",
                extractor_name="scholarly-paper-v1",
            )

        with (
            patch("nexus.aspect_worker._extract_aspects_batch", fake_batch),
            patch("nexus.aspect_worker._extract_aspects", fake_single),
        ):
            worker = AspectExtractionWorker(
                poll_interval=0.05,
                batch_size=5,
            )
            worker.start()
            try:
                _wait_until(
                    lambda: _queue_size(_isolate_t2) == 0,
                    timeout=_WAIT_S,
                )
            finally:
                worker.stop(timeout=5.0)

        assert batch_calls == []
        assert single_calls == ["/p1.pdf"]


# ── Bounded backoff-retry ladder (RDR-163 P1, nexus-ztpt6) ──────────────────


class TestRetryClassification:
    """`_is_retryable` reuses BOTH retry.py transient predicates."""

    def test_transport_error_is_retryable(self) -> None:
        import httpx

        from nexus.aspect_worker import _is_retryable

        assert _is_retryable(httpx.ConnectError("connection refused"))

    def test_http_503_message_is_retryable(self) -> None:
        from nexus.aspect_worker import _is_retryable

        assert _is_retryable(Exception("upstream returned 503 service unavailable"))

    def test_value_error_is_not_retryable(self) -> None:
        from nexus.aspect_worker import _is_retryable

        assert not _is_retryable(ValueError("malformed record"))

    def test_type_error_is_not_retryable(self) -> None:
        from nexus.aspect_worker import _is_retryable

        assert not _is_retryable(TypeError("programming bug"))

    def test_plain_exception_is_not_retryable(self) -> None:
        from nexus.aspect_worker import _is_retryable

        assert not _is_retryable(Exception("nothing transient here"))


class TestBackoffInterval:
    """`_backoff_interval_seconds` doubles per attempt with deterministic jitter."""

    def test_no_jitter_doubles_per_attempt(self) -> None:
        from nexus.aspect_worker import _RETRY_BASE_SECONDS, _backoff_interval_seconds

        mid = lambda: 0.5  # jitter factor exactly 1.0  # noqa: E731
        assert _backoff_interval_seconds(0, rng=mid) == int(_RETRY_BASE_SECONDS)
        assert _backoff_interval_seconds(1, rng=mid) == int(_RETRY_BASE_SECONDS * 2)
        assert _backoff_interval_seconds(3, rng=mid) == int(_RETRY_BASE_SECONDS * 8)

    def test_jitter_bounds_are_plus_minus_fraction(self) -> None:
        from nexus.aspect_worker import (
            _RETRY_BASE_SECONDS,
            _RETRY_JITTER_FRACTION,
            _backoff_interval_seconds,
        )

        base = _RETRY_BASE_SECONDS * 4  # retry_count=2
        lo = _backoff_interval_seconds(2, rng=lambda: 0.0)  # factor 1-frac
        hi = _backoff_interval_seconds(2, rng=lambda: 1.0)  # factor 1+frac
        assert lo == int(base * (1.0 - _RETRY_JITTER_FRACTION))
        assert hi == int(base * (1.0 + _RETRY_JITTER_FRACTION))


# ── nexus-w8lg1: the queue row carries the CATALOG doc_id ────────────────────


@pytest.mark.t2_tenant
class TestEnqueueHookDocIdWiring:
    """nexus-w8lg1 (6.3.0 live shakeout finding #1): the enqueue hook must
    persist the catalog tumbler it was handed as the row's ``doc_id`` —
    verbatim, no substitution anywhere between fire_document and the
    queue write. The live bug shipped the T3 chunk hash instead, which
    the engine's composite FK rejected (typed 409) on every CLI store
    put. SQLite has no FK, so this pins the WIRING (the class of bug
    that actually occurred) on every CI run; the FK itself is exercised
    by the --fullstack rehearsal."""

    def test_enqueue_persists_catalog_doc_id_verbatim(self, _isolate_t2):
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        # Engine substrate (RDR-155 P4b P0a', idiom 6): the queue's
        # doc_id carries a REAL FK to catalog_documents, so seed the
        # catalog row through the engine and use ITS tumbler — the
        # wiring assertion (verbatim persistence) is unchanged, and the
        # FK leg is exercised live.
        from nexus.catalog.http_catalog_client import HttpCatalogClient
        from tests._catalog_fixture_ops import register_seed_collections

        register_seed_collections("knowledge__delos")
        with HttpCatalogClient() as cat:
            owner = cat.register_owner(
                "wiring-repo",
                "repo",
                repo_hash="deadbeef",
            )
            tumbler = cat.register(
                owner,
                "doc-id wiring doc",
                content_type="paper",
                physical_collection="knowledge__delos",
            )
        doc_id = str(tumbler)

        chunk_id = "bf715bbd" + "0" * 24  # the WRONG identity (T3 chunk hash)
        aspect_extraction_enqueue_hook(
            source_path=chunk_id,
            collection="knowledge__delos",
            content="note body",
            doc_id=doc_id,
        )

        with T2Database(_isolate_t2) as db:
            row = _claim_aspect_task(db)
        assert row is not None
        assert row.doc_id == doc_id
        assert row.source_path == chunk_id

    def test_enqueue_empty_doc_id_refused_and_logged(self, _isolate_t2, monkeypatch):
        """hygiene-001 (nexus-tk070.p6a follow-on), review round item B
        (critic C2) SUPERSEDES the original "doc_id stays empty" contract
        AND the prior turn's "the engine's 400 is caught and logged as
        aspect_extraction_enqueue_failed" contract: the resolve-or-skip
        decision now happens BEFORE any enqueue call is attempted, at the
        choke point (aspect_extraction_enqueue_hook itself). A blank
        doc_id that the catalog cannot resolve by (collection, source_path)
        SKIPS the enqueue entirely -- the engine's own 400 is never reached
        at all, so the request-level "doc_id required" message is not the
        right thing to look for any more; the hook's own
        aspect_enqueue_skipped_no_doc_id warning is."""
        from structlog.testing import capture_logs

        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        # No catalog entry anywhere resolves this source_path -- pin that
        # explicitly rather than relying on the test's tmp environment
        # happening to have no matching catalog registration.
        monkeypatch.setattr(mod, "_resolve_doc_id_for_enqueue", lambda *a, **k: "")

        with capture_logs() as cap:
            aspect_extraction_enqueue_hook(
                source_path="c" * 32,
                collection="knowledge__delos",
                content="body",
            )
        with T2Database(_isolate_t2) as db:
            row = _claim_aspect_task(db)
        assert row is None, "an unresolvable doc_id must be refused, not enqueued"
        skipped = [
            e for e in cap if e.get("event") == "aspect_enqueue_skipped_no_doc_id"
        ]
        assert skipped, "the skip must be logged, not silently swallowed"
        assert skipped[0].get("collection") == "knowledge__delos"
        assert skipped[0].get("source_path") == "c" * 32

    def test_enqueue_blank_doc_id_resolved_via_catalog_lookup_then_enqueued(
        self, _isolate_t2, monkeypatch,
    ):
        """hygiene-001 review round item B: when the caller omits doc_id,
        the hook resolves it via the catalog reader by
        (collection, source_path) BEFORE deciding to skip -- a resolvable
        document must still enqueue, using the resolved tumbler."""
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        # A REAL registered catalog doc -- aspect_extraction_queue.doc_id
        # carries a genuine FK to catalog_documents, so a fabricated tumbler
        # like "1.2.3" 409s at the engine (integrity constraint violation).
        resolved_doc_id = _shared_doc_id()
        monkeypatch.setattr(
            mod, "_resolve_doc_id_for_enqueue",
            lambda collection, source_path: resolved_doc_id,
        )

        aspect_extraction_enqueue_hook(
            source_path="resolvable.md",
            collection="knowledge__delos",
            content="body",
        )
        with T2Database(_isolate_t2) as db:
            row = _claim_aspect_task(db)
        assert row is not None, "a resolvable doc_id must be enqueued, not skipped"
        assert row.doc_id == resolved_doc_id

    def test_enqueue_caller_supplied_doc_id_never_overridden_by_catalog_lookup(
        self, _isolate_t2, monkeypatch,
    ):
        """A caller-supplied doc_id must win outright -- the catalog
        resolution fallback must never even be consulted, let alone
        override it."""
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import aspect_extraction_enqueue_hook

        def _boom(*_a, **_k):
            raise AssertionError(
                "must not resolve via catalog when the caller already supplied doc_id"
            )

        monkeypatch.setattr(mod, "_resolve_doc_id_for_enqueue", _boom)

        aspect_extraction_enqueue_hook(
            source_path="/p1.pdf",
            collection="knowledge__delos",
            content="body",
            doc_id=_shared_doc_id(),
        )
        with T2Database(_isolate_t2) as db:
            row = _claim_aspect_task(db)
        assert row is not None
        assert row.doc_id == _shared_doc_id()


class TestAspectWakeSignal:
    """nexus-59611 stage 2: signal_aspect_wake() is the one producer-facing
    name every enqueue call site imports."""

    def test_creates_wake_file_when_absent(self, tmp_path: Path) -> None:
        from nexus.aspect_worker import ASPECT_WAKE_FILENAME, signal_aspect_wake

        config_dir = tmp_path / "cfg"
        signal_aspect_wake(config_dir)
        assert (config_dir / ASPECT_WAKE_FILENAME).exists()

    def test_touches_existing_file_to_a_newer_mtime(self, tmp_path: Path) -> None:
        import os

        from nexus.aspect_worker import ASPECT_WAKE_FILENAME, signal_aspect_wake

        config_dir = tmp_path / "cfg"
        config_dir.mkdir()
        wake_path = config_dir / ASPECT_WAKE_FILENAME
        wake_path.touch()
        old_mtime = wake_path.stat().st_mtime
        os.utime(wake_path, (old_mtime - 10, old_mtime - 10))

        signal_aspect_wake(config_dir)

        assert wake_path.stat().st_mtime > old_mtime - 10

    def test_resolves_config_dir_via_nexus_config_dir_when_omitted(self) -> None:
        """No config_dir arg -> falls back to nexus_config_dir(), already
        isolated to a tmp path by the suite-wide autouse fixture."""
        from nexus import config as _config
        from nexus.aspect_worker import ASPECT_WAKE_FILENAME, signal_aspect_wake

        signal_aspect_wake()

        assert (_config.nexus_config_dir() / ASPECT_WAKE_FILENAME).exists()

    def test_oserror_is_swallowed_not_raised(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Best-effort: a touch failure must never fail the enqueue that
        just succeeded."""
        from nexus.aspect_worker import signal_aspect_wake

        def _boom(self, *a, **k):  # noqa: ANN001, ARG001
            raise OSError("disk full")

        monkeypatch.setattr(Path, "touch", _boom)

        signal_aspect_wake(tmp_path / "cfg")  # must not raise


class TestWaitForWakeOrTimeout:
    """nexus-59611 stage 2: AspectExtractionWorker._wait_for_wake_or_timeout
    is the consumer half of the wake mechanism. WAKE_CHECK_INTERVAL_S is
    monkeypatched down in this class so these tests observe real (but tiny)
    elapsed time rather than burning real multi-second sleeps."""

    @pytest.fixture(autouse=True)
    def _fast_tick(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import nexus.aspect_worker as mod

        monkeypatch.setattr(mod, "WAKE_CHECK_INTERVAL_S", 0.02)

    @staticmethod
    def _worker():
        from nexus.aspect_worker import AspectExtractionWorker

        w = AspectExtractionWorker()
        # Baseline as start() would, without spawning the run-loop thread.
        w._last_wake_mtime = w._read_wake_mtime()
        return w

    def test_times_out_when_no_wake(self) -> None:
        w = self._worker()
        started = time.monotonic()
        w._wait_for_wake_or_timeout(0.1)
        assert time.monotonic() - started >= 0.1

    def test_returns_early_on_new_touch_during_wait(self) -> None:
        import threading

        from nexus.aspect_worker import signal_aspect_wake

        w = self._worker()
        baseline_mtime = w._last_wake_mtime
        timer = threading.Timer(0.05, signal_aspect_wake)
        timer.start()
        try:
            w._wait_for_wake_or_timeout(5.0)
        finally:
            timer.cancel()
        # nexus-scc9t: assert on the code's own decision, not a wall-clock
        # elapsed bound (a loaded box can blow a 1.0s bound with no
        # regression present). _last_wake_mtime is updated ONLY on the
        # wake branch (nexus/aspect_worker.py's
        # _wait_for_wake_or_timeout) -- the timeout and stop-event
        # branches return without touching it -- so a changed value
        # proves the wake fired and was observed, independent of how
        # long that observation actually took in real time.
        assert w._last_wake_mtime != baseline_mtime, (
            "wait did not exit via the wake branch -- looks like it "
            "waited out the full timeout instead of waking early"
        )

    def test_touch_before_baseline_does_not_cause_spurious_wake(self) -> None:
        """A wake that landed BEFORE the baseline was captured (e.g. a stale
        touch from before start()) must not fire the very first wait — it
        is already the remembered baseline, not a new change."""
        from nexus.aspect_worker import signal_aspect_wake

        signal_aspect_wake()  # touch BEFORE the worker baselines
        w = self._worker()  # baseline captures this touch's mtime

        started = time.monotonic()
        w._wait_for_wake_or_timeout(0.1)
        assert time.monotonic() - started >= 0.1  # no spurious immediate wake

    def test_stop_event_interrupts_wait_immediately(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import threading

        w = self._worker()
        poll_count = 0
        orig_read = w._read_wake_mtime

        def _counting_read() -> float | None:
            nonlocal poll_count
            poll_count += 1
            return orig_read()

        monkeypatch.setattr(w, "_read_wake_mtime", _counting_read)

        timer = threading.Timer(0.05, w._stop_event.set)
        timer.start()
        try:
            w._wait_for_wake_or_timeout(5.0)
        finally:
            timer.cancel()
        # nexus-scc9t: count loop iterations instead of measuring wall
        # time. WAKE_CHECK_INTERVAL_S is 0.02s (the _fast_tick fixture);
        # a full 5.0s timeout would poll _read_wake_mtime roughly 250
        # times. Returning after a handful of ticks proves the stop
        # event interrupted the wait promptly, regardless of how long
        # each tick's real wall-clock delay actually was under scheduler
        # contention -- a loaded box can inflate that delay without ever
        # changing the tick COUNT.
        assert poll_count < 20, (
            f"{poll_count} wake-file polls before returning -- looks "
            f"like the stop event did not interrupt the wait"
        )

    def test_explicit_config_dir_is_the_wake_source(self, tmp_path: Path) -> None:
        """nexus-59611 stage 2 (review): a worker bound to an explicit
        config_dir (the daemon's --config-dir) wakes on a touch THERE and
        ignores the ambient dir, which is where a producer running without
        the flag would write."""
        import threading

        from nexus.aspect_worker import AspectExtractionWorker, signal_aspect_wake

        cfg = tmp_path / "cfg"
        w = AspectExtractionWorker(config_dir=cfg)
        w._last_wake_mtime = w._read_wake_mtime()

        # Ambient touch: not our dir, must NOT wake.
        signal_aspect_wake()
        started = time.monotonic()
        w._wait_for_wake_or_timeout(0.1)
        assert time.monotonic() - started >= 0.1

        # Touch in the bound dir: wakes.
        baseline_mtime = w._last_wake_mtime
        timer = threading.Timer(0.05, signal_aspect_wake, args=(cfg,))
        timer.start()
        try:
            w._wait_for_wake_or_timeout(5.0)
        finally:
            timer.cancel()
        # nexus-scc9t: see test_returns_early_on_new_touch_during_wait --
        # the wake branch is the only one that updates _last_wake_mtime,
        # so this proves the wake fired without measuring wall time.
        assert w._last_wake_mtime != baseline_mtime, (
            "wait did not exit via the wake branch -- looks like it "
            "waited out the full timeout instead of waking early"
        )

    def test_bind_config_dir_rebaselines(self, tmp_path: Path) -> None:
        """A touch that predates bind_config_dir() is the baseline, not a wake."""
        from nexus.aspect_worker import AspectExtractionWorker, signal_aspect_wake

        cfg = tmp_path / "cfg"
        signal_aspect_wake(cfg)
        w = AspectExtractionWorker()
        w.bind_config_dir(cfg)
        assert w._wake_config_dir() == cfg
        started = time.monotonic()
        w._wait_for_wake_or_timeout(0.1)
        assert time.monotonic() - started >= 0.1

    def test_a_touch_wakes_exactly_once(self) -> None:
        """After a wake fires one wait early, the NEXT wait (a fresh call)
        must not immediately re-fire on that same, now-stale touch."""
        from nexus.aspect_worker import signal_aspect_wake

        w = self._worker()
        signal_aspect_wake()
        w._wait_for_wake_or_timeout(5.0)  # consumes the touch, returns early

        started = time.monotonic()
        w._wait_for_wake_or_timeout(0.1)  # no NEW touch -> must time out
        assert time.monotonic() - started >= 0.1


class TestWaitForWakeOrTimeoutBackstopDeadline:
    """The backstop's deadline arithmetic under a fake clock — proves
    DEFAULT_POLL_INTERVAL_S is genuinely waited out (no wake, no stop)
    without burning 300 real seconds."""

    def test_backstop_still_fires_at_full_poll_interval(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import nexus.aspect_worker as mod
        from nexus.aspect_worker import AspectExtractionWorker, DEFAULT_POLL_INTERVAL_S

        fake_now = [0.0]
        module_time(monkeypatch, mod).monotonic = lambda: fake_now[0]

        class _FakeEvent:
            def wait(self, timeout: float) -> bool:
                fake_now[0] += timeout
                return False

        w = AspectExtractionWorker()
        w._last_wake_mtime = w._read_wake_mtime()
        w._stop_event = _FakeEvent()

        w._wait_for_wake_or_timeout(DEFAULT_POLL_INTERVAL_S)

        assert fake_now[0] >= DEFAULT_POLL_INTERVAL_S
        # Ticked in WAKE_CHECK_INTERVAL_S-sized steps, not one big sleep.
        assert fake_now[0] < DEFAULT_POLL_INTERVAL_S + mod.WAKE_CHECK_INTERVAL_S


class TestDefaultPollInterval:
    """nexus-59611: the idle ``claim_batch`` poll is the dominant edge load
    (measured 2026-08-28 by conexus: 99.05% of claim_batch responses empty
    over 6h, ~45k requests/day, ~80% of ALL edge traffic, against an arrival
    rate of ~16 items/hour). There is no server-held long poll and no
    env/config override, so the constructor default IS the production
    cadence. Pin it on every entry point that can build a worker, and pin
    the floor with the measurement, so a future "make it snappier" edit has
    to argue with the numbers.

    Stage 2 (2026-08-29) restates the floor: this constant is now a
    BACKSTOP, not the real-time claim cadence — a same-box producer wakes
    the worker immediately via the local wake file (see
    ``TestAspectWakeSignal`` / ``TestWaitForWakeOrTimeout`` below), so
    ``DEFAULT_POLL_INTERVAL_S`` only needs to be short enough to catch a
    cross-box arrival or a missed wake, not the real arrival rate.
    """

    def test_every_entry_point_shares_one_default(self) -> None:
        import inspect

        from nexus.aspect_worker import (
            DEFAULT_POLL_INTERVAL_S,
            AspectExtractionWorker,
            ensure_worker_started,
        )
        from nexus.daemon.aspect_worker_daemon import _default_worker_factory

        assert AspectExtractionWorker()._poll_interval == DEFAULT_POLL_INTERVAL_S
        assert (
            inspect.signature(ensure_worker_started).parameters["poll_interval"].default
            == DEFAULT_POLL_INTERVAL_S
        )
        # The production constructor (RDR-173 leased daemon host).
        assert _default_worker_factory()._poll_interval == DEFAULT_POLL_INTERVAL_S

    def test_default_is_the_backstop_cadence(self) -> None:
        from nexus.aspect_worker import DEFAULT_POLL_INTERVAL_S

        # 300s backstop + local wake (stage 2): same-box arrivals are
        # claimed near-immediately via the wake file, so the backstop only
        # has to catch a cross-box arrival or a missed wake — it no longer
        # needs to track the real arrival rate. A cut BELOW 300 needs a
        # fresh measurement showing the wake path is insufficient on its own.
        assert DEFAULT_POLL_INTERVAL_S >= 300.0
        # Explicit overrides still work — tests drive the loop at 50 ms.
        from nexus.aspect_worker import AspectExtractionWorker

        assert AspectExtractionWorker(poll_interval=0.05)._poll_interval == 0.05


@pytest.mark.t2_tenant
class TestBestEffortQueueDepthSharedClient:
    """nexus-m20mf P3 fold-in (round-2 critique finding 2):
    ``_best_effort_queue_depth`` shares the ACTIVE index run's client
    (when there is one) instead of always building its own dedicated
    9th pool, now that ``_get``/``pending_count`` carry a per-request
    ``timeout=`` override letting it keep its strict 2s cap either way."""

    def test_outside_an_index_run_builds_its_own_dedicated_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No active ``index_repository()`` run -- byte-identical to
        pre-fix behavior: its own client, unshared."""
        import httpx

        from nexus.aspect_worker import _best_effort_queue_depth
        from nexus.mcp_infra import current_index_run_t2_client

        assert current_index_run_t2_client() is None  # clean before this test

        tally: list[int] = []
        orig_init = httpx.Client.__init__

        def _counting_init(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003 — matches httpx's own signature
            tally.append(1)
            orig_init(self, *args, **kwargs)

        monkeypatch.setattr(httpx.Client, "__init__", _counting_init)

        _best_effort_queue_depth()  # return value not asserted -- may be None on a slow/absent daemon; the CONSTRUCTION shape is what's under test

        # RDR-235: the diagnostic reads one side now, the ``aspects`` tuple store,
        # on its own 2 s client (the table queue is retired).
        assert len(tally) == 1, (
            f"expected the diagnostic to build exactly 1 dedicated httpx.Client() "
            f"(the tuple store) outside an active index run; got {len(tally)}"
        )

    def test_inside_an_index_run_shares_the_run_client_and_keeps_its_cap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Inside ``use_shared_t2_client_for_index_run``, the diagnostic's
        tuple store must share that client (zero additional httpx.Client()
        constructions) AND still cap ITS OWN call via
        ``subspace_stats(timeout=2.0)`` -- proving the earlier "sharing
        would defeat the 2s cap" framing no longer holds."""
        import httpx

        from nexus.aspect_worker import _best_effort_queue_depth
        from nexus.db.t2._refreshable_client import build_shared_t2_client
        from nexus.db.t2.http_tuple_store import HttpTupleStore
        from nexus.mcp_infra import use_shared_t2_client_for_index_run

        shared = build_shared_t2_client()
        captured_timeouts: list[float | None] = []
        orig_subspace_stats = HttpTupleStore.subspace_stats

        def _capturing_subspace_stats(self, subspace, *, timeout=None, single_shot=False):  # noqa: ANN001, ANN202
            captured_timeouts.append(timeout)
            return orig_subspace_stats(self, subspace, timeout=timeout, single_shot=single_shot)

        monkeypatch.setattr(HttpTupleStore, "subspace_stats", _capturing_subspace_stats)

        tally: list[int] = []
        orig_init = httpx.Client.__init__

        def _counting_init(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            tally.append(1)
            orig_init(self, *args, **kwargs)

        monkeypatch.setattr(httpx.Client, "__init__", _counting_init)

        try:
            with use_shared_t2_client_for_index_run(shared):
                _best_effort_queue_depth()
        finally:
            shared.close()

        assert tally == [], (
            f"expected ZERO additional httpx.Client() constructions -- the "
            f"diagnostic must reuse the active index run's client; got "
            f"{len(tally)}"
        )
        assert captured_timeouts == [2.0], (
            f"expected the strict 2s per-call cap to still apply even when "
            f"sharing the run's (longer-timeout) client; got "
            f"{captured_timeouts}"
        )


# ── RDR-235: the worker on the aspects tuple queue (nexus-5r2sc.3.3) ─────────
#
# Unit level: a fake HttpTupleStore with the engine's one-claim-per-claimant
# rule (F25), so the slot fan-out, the verdict map, the 409 bound and the loop's
# alternation are asserted without an engine. The engine-backed scenarios are in
# tests/test_aspect_worker_tuples.py.

import json as _json
import threading as _threading
from types import SimpleNamespace as _NS


class _FakeTuples:
    """The slice of ``HttpTupleStore`` the worker uses, with F25: a claimant that
    holds a claim is handed the same claim again."""

    def __init__(self, bodies=(), *, attempts=0, order=None) -> None:  # noqa: ANN001
        self.tasks = [
            _NS(id=f"task{i}", body=b if isinstance(b, str) else _json.dumps(b), attempts=attempts)
            for i, b in enumerate(bodies)
        ]
        self.held: dict = {}
        self.calls: list[tuple] = []
        self.order = order if order is not None else []
        self.fail_ack_once = False
        self.raise_on: dict = {}
        self.park_sleep = 0.0
        self._n = 0
        self._lock = _threading.Lock()

    def _take(self, claimant):  # noqa: ANN001
        with self._lock:
            if claimant in self.held:
                return self.held[claimant]
            if not self.tasks:
                return None
            row = self.tasks.pop(0)
            self._n += 1
            got = (row, f"claim{self._n}")
            self.held[claimant] = got
            return got

    def _maybe_raise(self, op) -> None:  # noqa: ANN001
        exc = self.raise_on.get(op)
        if exc is not None:
            raise exc

    def inp(self, subspace, keys, *, claimant, lease_s):  # noqa: ANN001
        self.calls.append(("inp", claimant, lease_s))
        self.order.append("inp")
        self._maybe_raise("inp")
        return self._take(claimant)

    def in_(self, subspace, keys, *, claimant, lease_s, timeout_s=0):  # noqa: ANN001
        self.calls.append(("in_", claimant, lease_s, timeout_s))
        self.order.append("in_")
        self._maybe_raise("in_")
        got = self._take(claimant)
        if got is None and self.park_sleep:
            time.sleep(self.park_sleep)
        return got

    def _end(self, op, claim_id, claimant, **kw) -> None:  # noqa: ANN001
        self.calls.append((op, claim_id, claimant, kw))
        self._maybe_raise(op)
        if op == "ack" and self.fail_ack_once:
            self.fail_ack_once = False
            raise RuntimeError("transport blip")
        with self._lock:
            if self.held.get(claimant, (None, None))[1] == claim_id:
                del self.held[claimant]

    def ack(self, claim_id, claimant):  # noqa: ANN001
        self._end("ack", claim_id, claimant)

    def nack(self, claim_id, claimant, *, retry_after_s=None, dead=False):  # noqa: ANN001
        self._end("nack", claim_id, claimant, retry_after_s=retry_after_s, dead=dead)

    def release(self, claim_id, claimant):  # noqa: ANN001
        self._end("release", claim_id, claimant)

    def renew(self, claim_id, claimant, lease_s):  # noqa: ANN001
        self.calls.append(("renew", claim_id, claimant, lease_s))
        self._maybe_raise("renew")

    def _drop(self, claimant, claim_id) -> None:  # noqa: ANN001
        with self._lock:
            if self.held.get(claimant, (None, None))[1] == claim_id:
                del self.held[claimant]

    def ops(self, name):  # noqa: ANN001
        return [c for c in self.calls if c[0] == name]


class _FakeTupleDb:
    def __init__(self, tuples) -> None:  # noqa: ANN001
        self.tuples = tuples
        self.completed: list = []
        self.complete_raises: list = []

    def complete_aspect(self, fields, claim_id=None, claimant=None, collection_id=None):  # noqa: ANN001
        if claim_id is not None and self.complete_raises:
            raise self.complete_raises.pop(0)
        self.completed.append((fields["source_path"], claim_id, claimant))
        if claim_id is not None:
            self.tuples.calls.append(("persist", claim_id, claimant))
            self.tuples._drop(claimant, claim_id)  # what the real call's ack does
        return True


def _task_body(i=0, collection="knowledge__delos", doc_id=None):  # noqa: ANN001
    return {"collection": collection, "source_path": f"/p{i}.md",
            "doc_id": doc_id or f"1.1.{i}", "content_hash": "h"}


@pytest.fixture
def tuple_env(monkeypatch: pytest.MonkeyPatch):
    """Route the worker's service calls to a fake db and record the tuple module's
    log events (``capture_logs`` cannot see a logger that bound on first use)."""
    import nexus.aspect_worker as aw
    import nexus.mcp_infra as infra

    events: list[str] = []

    class _Events:
        def __getattr__(self, level):  # noqa: ANN001
            return lambda event, **kw: events.append(event)

    monkeypatch.setattr("nexus.aspect_worker_tuples._log", _Events())
    state = _NS(events=events, gone=set(), db=None)

    def install(db):  # noqa: ANN001
        state.db = db
        monkeypatch.setattr(infra, "t2_index_write", lambda fn, **kw: fn(db))

    class _Cat:
        def by_doc_id(self, doc_id):  # noqa: ANN001
            return None if doc_id in state.gone else _NS(tumbler=doc_id)

    monkeypatch.setattr(aw, "_resolve_catalog_reader", lambda: _Cat())
    state.install = install
    return state


def _record_for(collection, source_path):  # noqa: ANN001
    from nexus.aspect_extractor import AspectRecord

    return AspectRecord(
        collection=collection, source_path=source_path, problem_formulation="P",
        proposed_method=None, experimental_datasets=[], experimental_baselines=[],
        experimental_results=None, extras={}, confidence=0.9,
        extracted_at="2026-10-29T00:00:00+00:00", model_version="m", extractor_name="e",
    )


def _tuple_worker(**opts):  # noqa: ANN001
    from nexus.aspect_worker import AspectExtractionWorker

    return AspectExtractionWorker(poll_interval=0.05, tuple_options=opts or None)


class TestTupleWorkerIdentity:
    def test_slot_claimants_fit_the_128_byte_ceiling_whatever_the_tenant(self) -> None:
        from nexus.aspect_worker_tuples import worker_id
        from nexus.db.t2.http_tuple_store import _MAX_CLAIMANT_BYTES

        w = worker_id("é" * 4000, pid=2**31, nonce="deadbeef")
        for slot in range(5):
            assert len(f"{w}:{slot}".encode()) <= _MAX_CLAIMANT_BYTES

    def test_two_workers_in_one_process_get_different_ids(self) -> None:
        a, b = _tuple_worker(), _tuple_worker()
        assert a._worker_id != b._worker_id, "the start nonce differs per worker"

    def test_the_constants_equal_the_producers(self) -> None:
        from nexus.aspect_worker_tuples import KEYS, SUBSPACE
        from nexus.db.t2.http_aspect_queue import ASPECTS_KEYS, ASPECTS_SUBSPACE

        assert (SUBSPACE, KEYS) == (ASPECTS_SUBSPACE, ASPECTS_KEYS)


class TestTupleSlotFanOut:
    def test_an_idle_batch_is_four_inp_and_one_parked_in_with_an_explicit_lease(
        self, tuple_env,  # noqa: ANN001
    ) -> None:
        tuples = _FakeTuples()
        tuple_env.install(_FakeTupleDb(tuples))
        side = _tuple_worker()._tuple_side

        claims, failed = side.claim_batch(park=True)

        assert claims == [] and not failed
        w = side.worker_id
        assert sorted(c[1] for c in tuples.calls) == sorted(f"{w}:{s}" for s in range(5))
        assert [c for c in tuples.calls if c[0] == "inp"] == [
            ("inp", f"{w}:{s}", 600) for s in (1, 2, 3, 4)
        ]
        assert tuples.ops("in_") == [("in_", f"{w}:0", 600, 25)], "slot 0 parks 25 s with a 600 s lease"

    def test_without_a_park_every_slot_is_an_inp(self, tuple_env) -> None:  # noqa: ANN001
        tuples = _FakeTuples()
        tuple_env.install(_FakeTupleDb(tuples))
        side = _tuple_worker()._tuple_side
        side.claim_batch(park=False)
        assert tuples.ops("in_") == [] and len(tuples.ops("inp")) == 5

    def test_a_worker_holding_claims_does_not_park(self, tuple_env) -> None:  # noqa: ANN001
        tuples = _FakeTuples([_task_body(i) for i in range(2)])
        tuple_env.install(_FakeTupleDb(tuples))
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=True)
        assert len(claims) == 2
        assert tuples.ops("in_") == [], "claims in hand: slot 0 probes instead of sitting in a park"

    def test_five_tasks_are_five_claimants(self, tuple_env) -> None:  # noqa: ANN001
        tuples = _FakeTuples([_task_body(i) for i in range(5)])
        tuple_env.install(_FakeTupleDb(tuples))
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=True)
        assert sorted(c.slot for c in claims) == [0, 1, 2, 3, 4]
        assert len({c.claimant for c in claims}) == 5 and len({c.task_id for c in claims}) == 5

    def test_a_failed_ack_is_re_served_on_its_own_slot_and_finished(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        tuples = _FakeTuples([_task_body(0)])
        tuple_env.install(_FakeTupleDb(tuples))
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects",
                            lambda content, source_path, collection, **kw: None)
        tuples.fail_ack_once = True
        side = _tuple_worker()._tuple_side
        first, _ = side.claim_batch(park=False)
        side.process(first)
        assert len(side.held()) == 1, "the ack failed: the claim is still held"

        again, _ = side.claim_batch(park=False)

        assert [(c.slot, c.claim_id) for c in again] == [(first[0].slot, first[0].claim_id)]
        side.process(again)
        assert side.held() == [] and len(tuples.ops("ack")) == 2

    def test_a_park_cap_refusal_from_the_engine_is_a_failed_claim_not_a_crash(
        self, tuple_env,  # noqa: ANN001
    ) -> None:
        """Scenario 15's refusal arm (moved here from the engine journey in
        tests/test_aspect_worker_tuples.py, nexus-9edxe round 3): the engine's
        per-claimant park cap answers the parked ``in_``; the batch reports a failed
        claim. The engine journey never made the engine refuse (it replaced
        ``HttpTupleStore.in_``), so this is the same fault on the fake."""
        from nexus.db.t2.http_tuple_store import ParkCapExceededError

        tuples = _FakeTuples()
        tuples.raise_on["in_"] = ParkCapExceededError("cap")
        tuple_env.install(_FakeTupleDb(tuples))
        side = _tuple_worker()._tuple_side

        claims, failed = side.claim_batch(park=True)

        assert claims == [] and failed, "a park-cap refusal is a failed claim"
        assert len(tuples.ops("inp")) == 4, "the four probing slots still ran"


class TestClaimRenewerBound:
    """Driven by a virtual clock (tests/_settle.py, nexus-3ceda.11) at the
    production cadence, so every round count below is exact under any load."""

    def test_renewal_stops_at_the_deadline_and_never_resumes(self) -> None:
        from nexus.aspect_worker_tuples import ClaimRenewer, HeldClaim

        clock = FakeClock()
        renewed: list = []
        claims = [HeldClaim(i, f"w:{i}", f"c{i}", f"t{i}", 0, None) for i in range(5)]
        r = ClaimRenewer(claims, renewed.append, interval_s=120.0, deadline_s=300.0,
                         lapse_errors=(KeyError,), clock=clock)
        r.start()
        clock.step(120.0)
        clock.step(120.0)
        assert r.rounds == 2 and len(renewed) == 10, "two rounds before the deadline"
        clock.advance(120.0)  # t=360, past the 300 s deadline: the loop exits
        settle(lambda: not r.stopped_at_deadline and {"rounds": r.rounds}, what="the renewer's deadline")
        r.stop()
        clock.advance(600.0)
        assert r.rounds == 2 and len(renewed) == 10, "past the deadline: silence"
        assert {c.claim_id for c in renewed} == {f"c{i}" for i in range(5)}, "every claim, by its own id"

    def test_stop_before_the_deadline_ends_it(self) -> None:
        from nexus.aspect_worker_tuples import ClaimRenewer, HeldClaim

        clock = FakeClock()
        renewed: list = []
        r = ClaimRenewer([HeldClaim(0, "w:0", "c0", "t0", 0, None)], renewed.append,
                         interval_s=120.0, deadline_s=3600.0, lapse_errors=(KeyError,), clock=clock)
        r.start()
        clock.step(120.0)
        r.stop()
        assert r._thread is not None and not r._thread.is_alive(), "stop() ended the renewer's loop"
        clock.advance(1200.0)
        assert len(renewed) == 1 and r.rounds == 1 and not r.stopped_at_deadline

    def test_a_lost_claim_is_dropped_from_the_set(self) -> None:
        from nexus.aspect_worker_tuples import ClaimRenewer, HeldClaim

        clock = FakeClock()
        seen: list = []

        def renew(c):  # noqa: ANN001
            seen.append(c.claim_id)
            if c.claim_id == "c0":
                raise KeyError("lapsed")

        claims = [HeldClaim(0, "w:0", "c0", "t0", 0, None), HeldClaim(1, "w:1", "c1", "t1", 0, None)]
        r = ClaimRenewer(claims, renew, interval_s=120.0, deadline_s=3600.0, lapse_errors=(KeyError,), clock=clock)
        r.start()
        for _ in range(3):
            clock.step(120.0)
        r.stop()
        assert r._thread is not None and not r._thread.is_alive(), "stop() ended the renewer's loop"
        assert seen == ["c0", "c1", "c1", "c1"], "c0 lapsed in round 1 and was never renewed again"

    def test_the_deadline_formula_is_the_extractors_worst_case_plus_the_margin(self) -> None:
        from nexus.aspect_extractor import worst_case_extract_seconds
        from nexus.aspect_worker_tuples import RENEW_DEADLINE_MARGIN_S

        # five one-document sub-batches: 5 * (3 * 180 + (2 + 5) * 1.25)
        assert worst_case_extract_seconds(5) == pytest.approx(2743.75)
        assert worst_case_extract_seconds(1) == pytest.approx(548.75)
        side = _tuple_worker()._tuple_side
        assert side._deadline_s(5) == pytest.approx(2743.75 + RENEW_DEADLINE_MARGIN_S)

    def test_extraction_keeps_the_claims_renewed_each_interval(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        tuples = _FakeTuples([_task_body(0), _task_body(1)])
        tuple_env.install(_FakeTupleDb(tuples))
        clock = FakeClock()

        def slow(items, **kw):  # noqa: ANN001
            clock.step(120.0)  # the extraction outlives two renewal intervals
            clock.step(120.0)
            return [_record_for(c, s) for (c, s, *_r) in items]

        monkeypatch.setattr("nexus.aspect_worker._extract_aspects_batch", slow)
        side = _tuple_worker(renew_every_s=120.0, deadline_s=lambda n: 3600.0, clock=clock)._tuple_side
        claims, _ = side.claim_batch(park=False)
        side.process(claims)

        renews = tuples.ops("renew")
        assert sorted((r[1], r[2]) for r in renews) == sorted([(c.claim_id, c.claimant) for c in claims] * 2), (
            "each held claim renewed once per interval, two intervals"
        )
        assert all(r[3] == 600 for r in renews)


class TestTupleVerdictMap:
    def _run(self, tuple_env, monkeypatch, result, *, attempts=0, body=None, db_setup=None):  # noqa: ANN001
        tuples = _FakeTuples([body if body is not None else _task_body(0)], attempts=attempts)
        db = _FakeTupleDb(tuples)
        if db_setup:
            db_setup(db)
        tuple_env.install(db)
        if isinstance(result, BaseException):
            def raiser(**kw):  # noqa: ANN001
                raise result
            monkeypatch.setattr("nexus.aspect_worker._extract_aspects", raiser)
        else:
            monkeypatch.setattr("nexus.aspect_worker._extract_aspects", lambda **kw: result)
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        return tuples, db

    @pytest.mark.parametrize(
        "result, op",
        [(None, "ack"), (ValueError("bad"), "nack"), (_record_for("knowledge__delos", "/p0.md"), "persist-ack")],
        ids=["acked-as-dropped", "dead", "persisted"],
    )
    def test_a_terminal_verdict_forgets_the_tasks_409_memory(
        self, tuple_env, monkeypatch, result, op,  # noqa: ANN001
    ) -> None:
        """nexus-5r2sc.3.9 L3: only a successful persist popped the task id, so a
        task acked or dead-lettered after one 409 left its entry, and a later
        unrelated 409 for the same task in this process went straight to dead."""
        tuples = _FakeTuples([_task_body(0)], attempts=0)
        db = _FakeTupleDb(tuples)
        tuple_env.install(db)
        if isinstance(result, BaseException):
            def raiser(**kw):  # noqa: ANN001, ANN202
                raise result
            monkeypatch.setattr("nexus.aspect_worker._extract_aspects", raiser)
        else:
            monkeypatch.setattr("nexus.aspect_worker._extract_aspects", lambda **kw: result)
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        (claim,) = claims
        side._superseded[claim.task_id] = 1  # an earlier 409 for this task
        side.process(claims)
        assert tuples.ops("ack") or tuples.ops("nack") or db.completed, "a verdict was reached"
        assert claim.task_id not in side._superseded

    def test_a_record_is_persisted_with_the_claim_pair_and_the_persist_call_acks(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        tuples, db = self._run(tuple_env, monkeypatch, _record_for("knowledge__delos", "/p0.md"))
        assert len(db.completed) == 1 and db.completed[0][1].startswith("claim")
        assert tuples.ops("ack") == [] and tuples.ops("nack") == [], "complete_aspect acks; the worker does not"

    def test_none_and_a_permanent_read_failure_are_acked_as_dropped(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.aspect_extractor import ExtractFail

        for result in (None, ExtractFail(uri="u", reason="unreachable", detail="d")):
            tuples, db = self._run(tuple_env, monkeypatch, result)
            assert len(tuples.ops("ack")) == 1 and db.completed == []

    def test_infra_unavailable_is_a_retryable_nack_on_the_ladder_never_a_drop(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.aspect_extractor import ExtractFail
        from nexus.aspect_worker import _RETRY_BASE_SECONDS

        r = ExtractFail(uri="u", reason="infra_unavailable", detail="T3 down")
        for attempts in (0, 2):
            tuples, _ = self._run(tuple_env, monkeypatch, r, attempts=attempts)
            assert tuples.ops("ack") == []
            (nack,) = tuples.ops("nack")
            base = _RETRY_BASE_SECONDS * 2 ** attempts
            assert nack[3]["dead"] is False
            assert 0.8 * base - 1 <= nack[3]["retry_after_s"] <= 1.2 * base, "indexed by the claimed tuple's attempts"

    def test_a_transport_read_failure_is_a_ladder_nack_never_a_drop(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.aspect_extractor import ExtractFail

        r = ExtractFail(uri="u", reason="transport", detail="T3 ConnectError")
        tuples, _ = self._run(tuple_env, monkeypatch, r, attempts=1)
        assert tuples.ops("ack") == []
        (nack,) = tuples.ops("nack")
        assert nack[3]["dead"] is False and nack[3]["retry_after_s"] > 0
        tuples, _ = self._run(tuple_env, monkeypatch, r, attempts=5)
        (nack,) = tuples.ops("nack")
        assert nack[3] == {"retry_after_s": None, "dead": True}, "the budget (5) is spent: dead"

    def test_a_retryable_raise_is_a_ladder_nack_and_the_cap_is_dead(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        import httpx

        tuples, _ = self._run(tuple_env, monkeypatch, httpx.ConnectError("down"), attempts=1)
        (nack,) = tuples.ops("nack")
        assert nack[3]["dead"] is False and nack[3]["retry_after_s"] > 0
        tuples, _ = self._run(tuple_env, monkeypatch, httpx.ConnectError("down"), attempts=5)
        (nack,) = tuples.ops("nack")
        assert nack[3] == {"retry_after_s": None, "dead": True}, "the budget (5) is spent: dead"

    def test_a_non_retryable_raise_is_dead_at_once(self, tuple_env, monkeypatch) -> None:  # noqa: ANN001
        tuples, _ = self._run(tuple_env, monkeypatch, ValueError("bad"))
        (nack,) = tuples.ops("nack")
        assert nack[3] == {"retry_after_s": None, "dead": True}

    def test_an_unattributable_row_is_dead(self, tuple_env, monkeypatch) -> None:  # noqa: ANN001
        # a file-routed collection with no source_uri and no resolvable doc: an absolute POSIX path
        # that this host should have placed is a defect of the record, not of the host, so it
        # dead-letters (a hand-back would cycle on it until the task's retention ended)
        rec = _record_for("rdr__nx", "/p0.md")
        tuples, db = self._run(
            tuple_env, monkeypatch, rec, body=_task_body(0, collection="rdr__nx"),
        )
        (nack,) = tuples.ops("nack")
        assert nack[3]["dead"] is True and db.completed == []

    @pytest.mark.skipif(os.name == "nt", reason="a drive-letter path is this host's own absolute form on Windows")
    @pytest.mark.parametrize("collection", ["rdr__nx", "docs__nx"])
    def test_a_task_for_another_oss_absolute_path_is_released_before_extraction(
        self, tuple_env, monkeypatch, collection,  # noqa: ANN001
    ) -> None:
        # the file may be on another host: no source_uri from file_routed_uri (a drive-letter path is
        # relative on POSIX) and none in the catalog row, so the claim goes back (release, no attempt)
        # and the extractor, which for an opted-in docs__ collection is an LLM call, is never reached
        monkeypatch.setattr("nexus.aspect_extractor._docs_opt_in_patterns", lambda: ["docs__*"])
        calls: list = []
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects", lambda **kw: calls.append(kw))
        monkeypatch.setattr(
            "nexus.aspect_worker._extract_aspects_batch", lambda items, **kw: calls.append(items),
        )
        body = {**_task_body(0, collection=collection), "source_path": "D:\\repo\\docs\\a.md"}
        tuples = _FakeTuples([body])
        db = _FakeTupleDb(tuples)
        tuple_env.install(db)
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        assert [c.elsewhere for c in claims] == [True]
        side.process(claims)
        assert len(tuples.ops("release")) == 1 and tuples.ops("nack") == [] and db.completed == []
        assert calls == [], "no extractor call for a task this host cannot place"
        assert side.handback_pause_s() > 0

    @pytest.mark.skipif(os.name == "nt", reason="a drive-letter path is this host's own absolute form on Windows")
    @pytest.mark.parametrize(("foreign", "reaches_local"), [(63, True), (70, False)])
    def test_the_walk_past_other_hosts_tasks_stops_at_its_limit(
        self, tuple_env, monkeypatch, foreign, reaches_local,  # noqa: ANN001
    ) -> None:
        from nexus.aspect_worker_tuples import ELSEWHERE_WALK_LIMIT

        bodies = [
            {**_task_body(i, collection="rdr__nx"), "source_path": f"D:\\r\\{i}.md"} for i in range(foreign)
        ]
        bodies.append(_task_body(foreign, collection="knowledge__delos"))  # the local task, newest
        db = _FakeTupleDb(_FakeTuples(bodies))
        tuple_env.install(db)
        claims, _ = _tuple_worker()._tuple_side.claim_batch(park=False)
        assert any(not c.elsewhere for c in claims) is reaches_local
        assert sum(c.elsewhere for c in claims) == min(foreign, ELSEWHERE_WALK_LIMIT)
        assert len({c.claimant for c in claims}) == len(claims), "every claim is under a claimant of its own"
        assert ("aspect_worker_walk_limit_reached" in tuple_env.events) is (not reaches_local), (
            "a walk that ends on its limit without a local task says so"
        )

    @pytest.mark.skipif(os.name == "nt", reason="a drive-letter path is this host's own absolute form on Windows")
    def test_the_renewer_deadline_counts_the_tasks_to_extract_not_the_walked_claims(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        seen: dict = {}

        class _Renewer:
            def __init__(self, claims, fn, **kw) -> None:  # noqa: ANN001
                seen.update(kw)

            def start(self) -> None:
                pass

            def stop(self) -> None:
                pass

        monkeypatch.setattr("nexus.aspect_worker_tuples.ClaimRenewer", _Renewer)
        bodies = [{**_task_body(i, collection="rdr__nx"), "source_path": f"D:\\r\\{i}.md"} for i in range(10)]
        bodies.append(_task_body(10, collection="knowledge__delos"))
        tuple_env.gone.add("1.1.10")  # the one local task ends as a retry nack: no extraction needed
        tuple_env.install(_FakeTupleDb(_FakeTuples(bodies)))
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        assert len(claims) == 11
        side.process(claims)
        assert seen["deadline_s"] == side._deadline_s(1)
        assert side._deadline_s(1) < side._deadline_s(11)

    @pytest.mark.skipif(os.name == "nt", reason="a drive-letter path is this host's own absolute form on Windows")
    def test_a_hand_back_whose_release_failed_is_retried_once_after_the_batch(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        bodies = [{**_task_body(i, collection="rdr__nx"), "source_path": f"D:\\r\\{i}.md"} for i in range(2)]
        tuples = _FakeTuples(bodies)
        tuple_env.install(_FakeTupleDb(tuples))
        real, failed = tuples.release, []

        def flaky(claim_id, claimant):  # noqa: ANN001
            if not failed:
                failed.append(claim_id)
                raise RuntimeError("transport blip")
            real(claim_id, claimant)

        tuples.release = flaky
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert len(failed) == 1 and len(tuples.ops("release")) == 2, "both tasks end released, the first on the retry"
        assert tuples.held == {} and side.held() == []
        assert side.handback_pause_s() > 0, "the retried hand-back counts: the batch handed everything back"

    @pytest.mark.skipif(os.name == "nt", reason="a drive-letter path is this host's own absolute form on Windows")
    def test_an_exception_out_of_the_batch_releases_every_claim_still_held(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        bodies = [{**_task_body(i, collection="rdr__nx"), "source_path": f"D:\\r\\{i}.md"} for i in range(3)]
        tuples = _FakeTuples(bodies)
        tuple_env.install(_FakeTupleDb(tuples))
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)

        def boom(_claims) -> None:  # noqa: ANN001
            raise RuntimeError("fault in the batch")

        monkeypatch.setattr(side, "_serve", boom)
        with pytest.raises(RuntimeError, match="fault in the batch"):
            side.process(claims)
        assert len(tuples.ops("release")) == 3 and tuples.held == {} and side.held() == []
        assert tuples.ops("nack") == [], "no attempt is counted"

    def test_a_malformed_body_is_dead_and_never_extracted(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        for body in ("not json", {"collection": "k"}, _json.dumps([1])):
            tuples, db = self._run(tuple_env, monkeypatch, None, body=body)
            (nack,) = tuples.ops("nack")
            assert nack[3]["dead"] is True and db.completed == []

    def test_a_missing_document_is_retried_once_then_acked_as_dropped_without_extraction(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        """nexus-1o3ft: the first claim of a task whose document is not visible is a
        short ladder nack (the catalog row may land a moment after the wake); the
        second claim of a still-missing document is the ack-as-dropped."""
        from nexus.aspect_worker import _RETRY_BASE_SECONDS

        tuple_env.gone.add("1.1.0")
        calls: list = []
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects", lambda **kw: calls.append(kw))
        for attempts in (0, 1):
            tuple_env.events.clear()
            tuples = _FakeTuples([_task_body(0)], attempts=attempts)
            tuple_env.install(_FakeTupleDb(tuples))
            side = _tuple_worker()._tuple_side
            claims, _ = side.claim_batch(park=False)
            side.process(claims)
            assert calls == []
            if attempts == 0:
                assert tuples.ops("ack") == [], "the first gone verdict is never a drop"
                (nack,) = tuples.ops("nack")
                assert nack[3]["dead"] is False
                assert 0.8 * _RETRY_BASE_SECONDS - 1 <= nack[3]["retry_after_s"] <= 1.2 * _RETRY_BASE_SECONDS
                assert "aspect_task_doc_not_visible_yet" in tuple_env.events
                assert "aspect_task_dropped_missing_doc" not in tuple_env.events
            else:
                assert tuples.ops("nack") == [] and len(tuples.ops("ack")) == 1
                assert "aspect_task_dropped_missing_doc" in tuple_env.events
                assert "aspect_task_doc_not_visible_yet" not in tuple_env.events

    def test_a_catalog_that_cannot_answer_is_not_a_missing_document(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        class _Down:
            def by_doc_id(self, d):  # noqa: ANN001
                raise RuntimeError("catalog down")

        monkeypatch.setattr("nexus.aspect_worker._resolve_catalog_reader", lambda: _Down())
        tuples, db = self._run(tuple_env, monkeypatch, _record_for("knowledge__delos", "/p0.md"))
        assert len(db.completed) == 1 and "aspect_task_dropped_missing_doc" not in tuple_env.events

    def test_a_lapsed_claim_drops_the_result_and_does_not_ack(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.db.t2.http_tuple_store import ClaimNotFoundError, ClaimOwnershipError

        for exc in (ClaimNotFoundError("gone"), ClaimOwnershipError("not yours")):
            tuples, db = self._run(
                tuple_env, monkeypatch, _record_for("knowledge__delos", "/p0.md"),
                db_setup=lambda d, e=exc: d.complete_raises.append(e),
            )
            assert db.completed == []
            assert tuples.ops("ack") == [] and tuples.ops("nack") == [] and tuples.ops("release") == []

    def test_a_bad_request_is_dead_and_a_conflict_climbs_the_ladder(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.db.t2.http_document_aspects_store import (
            AspectUpsertBadRequestError,
            AspectUpsertConflictError,
        )

        rec = _record_for("knowledge__delos", "/p0.md")
        tuples, _ = self._run(tuple_env, monkeypatch, rec,
                              db_setup=lambda d: d.complete_raises.append(AspectUpsertBadRequestError("400")))
        assert tuples.ops("nack")[0][3]["dead"] is True
        # a registered collection has an id (RDR-229 P4.0): its integrity conflict is the ladder's retry
        monkeypatch.setattr("nexus.aspect_worker_tuples.registry_collection_id", lambda _label: 7)
        tuples, _ = self._run(tuple_env, monkeypatch, rec,
                              db_setup=lambda d: d.complete_raises.append(AspectUpsertConflictError("409")))
        assert tuples.ops("nack")[0][3]["dead"] is False and tuples.ops("nack")[0][3]["retry_after_s"]

    def test_a_conflict_with_no_registry_id_is_the_freed_labels_release_not_a_counted_retry(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        """RDR-229 P4.0, the window between the claim and the id read: a task whose label the registry no longer holds
        (no id was read) and whose write by label the engine refused is released once with no attempt counted; the
        counted ladder is for a conflict on a collection the registry knows."""
        from nexus.db.t2.http_document_aspects_store import AspectUpsertConflictError

        monkeypatch.setattr("nexus.aspect_worker_tuples.registry_collection_id", lambda _label: None)
        tuples, _ = self._run(
            tuple_env, monkeypatch, _record_for("knowledge__delos", "/p0.md"),
            db_setup=lambda d: d.complete_raises.append(AspectUpsertConflictError("409")),
        )
        assert tuples.ops("nack") == [] and len(tuples.ops("release")) == 1

    @pytest.mark.parametrize(
        ("body", "verdict"),
        [
            ({"error": "collection_id 7 is not a registered collection", "reason": "unknown_collection_id", "collection_id": 7}, "ack"),
            ({"error": "claim not found", "reason": "something_else"}, "dead"),
            ({"error": "not found"}, "dead"),
            (None, "dead"),
        ],
        ids=["unknown-collection-id-is-moot", "another-reason-is-dead", "no-reason-is-dead", "no-body-is-dead"],
    )
    def test_only_a_404_unknown_collection_id_is_consumed_as_moot(
        self, tuple_env, monkeypatch, body, verdict,  # noqa: ANN001
    ) -> None:
        """RDR-229 P4.0: a collection deleted after the claim answers the by-id write 404 ``unknown_collection_id`` and the task is acked
        as moot (nothing can be written for a collection that is gone), logged. Any other 404, or one with no reason, is still the
        bare failure it was: raised and dead-lettered, so widening the verdict to ``status == 404`` goes red here."""
        import httpx

        req = httpx.Request("POST", "http://engine/v1/aspects/upsert")
        response = httpx.Response(404, request=req, **({} if body is None else {"json": body}))
        exc = httpx.HTTPStatusError("404", request=req, response=response)
        tuples, db = self._run(
            tuple_env, monkeypatch, _record_for("knowledge__delos", "/p0.md"),
            db_setup=lambda d: d.complete_raises.append(exc),
        )

        assert db.completed == []
        if verdict == "ack":
            assert len(tuples.ops("ack")) == 1 and tuples.ops("nack") == [] and tuples.ops("release") == []
            assert "aspect_task_dropped_collection_gone" in tuple_env.events
        else:
            (nack,) = tuples.ops("nack")
            assert nack[3]["dead"] is True and tuples.ops("ack") == []
            assert "aspect_task_dropped_collection_gone" not in tuple_env.events

    @pytest.mark.parametrize(
        "code, dead",
        [(500, False), (400, True)],
        ids=["500-is-a-ladder-retry", "400-control-is-dead"],
    )
    def test_a_bare_http_status_on_the_persist_call_is_a_ladder_retry_only_for_5xx(
        self, tuple_env, monkeypatch, code, dead,  # noqa: ANN001
    ) -> None:
        """nexus-5r2sc.3.9 M2 (moved off the engine, nexus-9edxe round 3): the persist
        call raises a bare ``httpx.HTTPStatusError`` (the real ``complete_aspect``
        adds nothing around ``HttpDocumentAspectsStore.upsert``). The generic retry
        predicate accepts only 429/502/503/504, so a computed extraction was
        dead-lettered on a 500; a 5xx is the ladder's retry and a 4xx stays dead."""
        import httpx

        req = httpx.Request("POST", "http://engine/v1/aspects/upsert")
        exc = httpx.HTTPStatusError(str(code), request=req, response=httpx.Response(code, request=req))
        tuples, db = self._run(
            tuple_env, monkeypatch, _record_for("knowledge__delos", "/p0.md"),
            db_setup=lambda d: d.complete_raises.append(exc),
        )

        assert db.complete_raises == [], "the persist call was reached exactly once"
        assert db.completed == [] and tuples.ops("ack") == []
        (nack,) = tuples.ops("nack")
        if dead:
            assert nack[3] == {"retry_after_s": None, "dead": True}
        else:
            assert nack[3]["dead"] is False and nack[3]["retry_after_s"] > 0

    @pytest.mark.parametrize(
        "case",
        ["t3-connect-error", "t3-5xx", "manifest-raises", "control-empty-read-is-dropped"],
    )
    def test_a_transport_failure_reading_t3_or_the_manifest_is_a_ladder_nack_never_a_drop(
        self, tuple_env, monkeypatch, case,  # noqa: ANN001
    ) -> None:
        """nexus-5r2sc.3.10 Critical 1 (moved off the engine, nexus-9edxe round 3): a
        transport failure reading T3 or the catalog manifest is a fact about the
        network, not the document. The REAL extractor and reader run (an MCP note
        task carries no text, so the extractor reads it through the manifest); only
        T3 and the catalog are stand-ins. The verdict is the worker's, and the fake
        queue records it exactly as the engine would be told."""
        import httpx

        collection = "knowledge__nx235t-abc123__bge-base-en-v15-768__v1"
        rows = [_NS(chash=c * 64, position=i) for i, c in enumerate("ab")]

        class _Cat:
            def get_manifest(self, doc_id):  # noqa: ANN001
                if case == "manifest-raises":
                    raise httpx.ConnectError("catalog unreachable")
                return rows

        calls: list = []

        def get(**kw):  # noqa: ANN001
            calls.append(kw)
            if case == "t3-connect-error":
                raise httpx.ConnectError("T3 unreachable")
            if case == "t3-5xx":
                req = httpx.Request("POST", "http://t3/v1/vectors/get")
                raise httpx.HTTPStatusError("500", request=req, response=httpx.Response(500, request=req))
            return {"ids": [], "documents": [], "metadatas": []}

        t3 = _NS(get_collection=lambda name: _NS(get=get))
        monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda *a, **k: _Cat())
        monkeypatch.setattr("nexus.aspect_extractor.get_t3", lambda: t3)
        tuples = _FakeTuples([_task_body(0, collection=collection)], attempts=0)
        tuple_env.install(_FakeTupleDb(tuples))
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        assert len(claims) == 1

        side.process(claims)

        if case != "manifest-raises":
            assert calls, "the read reached T3: the failure is the stub's, not an earlier skip"
        if case == "control-empty-read-is-dropped":
            assert len(tuples.ops("ack")) == 1 and tuples.ops("nack") == [], "an empty read is acked as dropped"
        else:
            assert tuples.ops("ack") == [], f"{case}: a transport failure is never a drop"
            (nack,) = tuples.ops("nack")
            assert nack[3]["dead"] is False and nack[3]["retry_after_s"] > 0, (case, nack)


class TestSupersededBound:
    def _side(self, tuple_env, monkeypatch, n=1):  # noqa: ANN001
        tuples = _FakeTuples([_task_body(0)] * n)
        db = _FakeTupleDb(tuples)
        tuple_env.install(db)
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects",
                            lambda **kw: _record_for("knowledge__delos", "/p0.md"))
        return tuples, db, _tuple_worker()._tuple_side

    def test_first_409_releases_and_the_repeat_is_nacked_dead(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.collection_errors import SupersededCollectionWriteError

        tuples, db, side = self._side(tuple_env, monkeypatch)
        db.complete_raises += [SupersededCollectionWriteError("old", "new")] * 2

        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert len(tuples.ops("release")) == 1 and tuples.ops("nack") == []

        tuples.tasks.append(_NS(id="task0", body=_json.dumps(_task_body(0)), attempts=0))
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert len(tuples.ops("release")) == 1
        (nack,) = tuples.ops("nack")
        assert nack[3]["dead"] is True and "aspect_worker_superseded_repeat_dead" in tuple_env.events
        assert db.completed == []

    def test_a_retired_no_successor_409_releases_once_and_the_repeat_is_nacked_dead(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        """RDR-229 R7: the engine's refusal of a write to a retired collection with no live successor is handled as the
        superseded 409 is: released once (no attempt counted), dead-lettered on the repeat, never a bare failure."""
        from nexus.collection_errors import RetiredNoSuccessorError

        tuples, db, side = self._side(tuple_env, monkeypatch)
        db.complete_raises += [RetiredNoSuccessorError("old", 41)] * 2

        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert len(tuples.ops("release")) == 1 and tuples.ops("nack") == []

        tuples.tasks.append(_NS(id="task0", body=_json.dumps(_task_body(0)), attempts=0))
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        (nack,) = tuples.ops("nack")
        assert nack[3]["dead"] is True and "aspect_worker_superseded_repeat_dead" in tuple_env.events
        assert db.completed == []

    def test_a_label_reserved_refusal_releases_once_and_the_repeat_is_nacked_dead(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        """RDR-229 P4.0: the freed label's write refused 409 ``label_reserved`` is the retired name's event: released once, no
        attempt counted, dead-lettered on the repeat."""
        from nexus.collection_errors import LabelReservedError

        tuples, db, side = self._side(tuple_env, monkeypatch)
        db.complete_raises += [LabelReservedError("knowledge__delos")] * 2

        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert len(tuples.ops("release")) == 1 and tuples.ops("nack") == []

        tuples.tasks.append(_NS(id="task0", body=_json.dumps(_task_body(0)), attempts=0))
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        (nack,) = tuples.ops("nack")
        assert nack[3]["dead"] is True and "aspect_worker_superseded_repeat_dead" in tuple_env.events
        assert db.completed == []

    def test_each_batch_reads_the_registry_id_afresh(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        """The per-batch memo of the registry read dies with its batch: a collection deleted and created again under the same label
        between two batches has a new id, and the second batch's claim carries it (a memo that outlived its batch would write the
        old id and be answered 404 ``unknown_collection_id``)."""
        ids = {"now": 7}
        monkeypatch.setattr("nexus.aspect_worker_tuples.registry_collection_id", lambda _label: ids["now"])
        tuples, db, side = self._side(tuple_env, monkeypatch)

        first, _ = side.claim_batch(park=False)
        assert [c.collection_id for c in first] == [7]
        side.process(first)

        ids["now"] = 8  # deleted and registered again under the same label
        tuples.tasks.append(_NS(id="task0", body=_json.dumps(_task_body(0)), attempts=0))
        second, _ = side.claim_batch(park=False)
        assert [c.collection_id for c in second] == [8]

    def test_a_release_that_answers_claim_not_found_is_not_an_error(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.collection_errors import SupersededCollectionWriteError
        from nexus.db.t2.http_tuple_store import ClaimNotFoundError

        tuples, db, side = self._side(tuple_env, monkeypatch)
        db.complete_raises.append(SupersededCollectionWriteError("old", "new"))
        tuples.raise_on["release"] = ClaimNotFoundError("lapsed meanwhile")
        claims, _ = side.claim_batch(park=False)
        side.process(claims)  # does not raise
        assert side.held() == [], "a claim the engine no longer knows is forgotten"
        assert "aspect_worker_verdict_failed" not in tuple_env.events

    def test_a_successful_task_forgets_its_409_history(self, tuple_env, monkeypatch) -> None:  # noqa: ANN001
        from nexus.collection_errors import SupersededCollectionWriteError

        tuples, db, side = self._side(tuple_env, monkeypatch)
        db.complete_raises.append(SupersededCollectionWriteError("old", "new"))
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert "task0" in side._superseded
        tuples.tasks.append(_NS(id="task0", body=_json.dumps(_task_body(0)), attempts=0))
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert "task0" not in side._superseded and len(db.completed) == 1


class TestBatchLevelFailureRouting:
    """A batch extraction that raises for the whole batch (nexus-hbnml review r1): a
    NON-retryable error falls back to one extraction per row, so one bad document is the only
    one dead-lettered; a retryable one keeps backing the batch off together."""

    def _batch(self, tuple_env, monkeypatch, exc, *, bad_path):  # noqa: ANN001
        tuples = _FakeTuples([
            {"collection": "knowledge__delos", "source_path": f"/papers/p{i}.pdf", "doc_id": f"1.1.{i}",
             "content_hash": "h"}
            for i in range(3)
        ])
        db = _FakeTupleDb(tuples)
        tuple_env.install(db)
        singles: list[str] = []

        def batch(items, **kw):  # noqa: ANN001
            raise exc

        def single(content, source_path, collection, **kw):  # noqa: ANN001
            singles.append(source_path)
            if source_path == bad_path:
                raise ValueError("this document cannot be parsed")
            return _record_for(collection, source_path)

        monkeypatch.setattr("nexus.aspect_worker._extract_aspects_batch", batch)
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects", single)
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        assert len(claims) == 3, "premise: one batch of three"
        side.process(claims)
        return tuples, db, singles

    def test_a_nonretryable_batch_error_costs_only_the_bad_row(self, tuple_env, monkeypatch) -> None:  # noqa: ANN001
        tuples, db, singles = self._batch(
            tuple_env, monkeypatch, ValueError("batch parse failed"), bad_path="/papers/p1.pdf")
        assert sorted(singles) == ["/papers/p0.pdf", "/papers/p1.pdf", "/papers/p2.pdf"], \
            "each row is extracted on its own after the batch failed"
        assert sorted(c[0] for c in db.completed) == ["/papers/p0.pdf", "/papers/p2.pdf"], "the healthy rows persisted"
        dead = [c for c in tuples.ops("nack") if c[3]["dead"]]
        assert len(dead) == 1, "only the bad document is dead-lettered"

    def test_a_retryable_batch_error_stays_batch_level(self, tuple_env, monkeypatch) -> None:  # noqa: ANN001
        import httpx

        import nexus.aspect_worker as aw

        exc = httpx.ConnectError("engine blip")
        assert aw._is_retryable(exc), "premise: a transport error is retryable"
        tuples, db, singles = self._batch(tuple_env, monkeypatch, exc, bad_path="/papers/p1.pdf")
        assert singles == [], "no per-row fallback: the whole batch backs off together"
        assert db.completed == []
        nacks = tuples.ops("nack")
        assert len(nacks) == 3 and not any(c[3]["dead"] for c in nacks), "three retry nacks, none dead"


class TestStandDownReleasesClaims:
    def test_a_self_fault_releases_every_held_claim_and_stands_down(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        import nexus.aspect_worker as aw

        tuples = _FakeTuples([_task_body(i) for i in range(3)])
        tuple_env.install(_FakeTupleDb(tuples))
        faults: list = []
        w = _tuple_worker()
        w.set_self_fault_handler(faults.append)

        def boom(items, **kw):  # noqa: ANN001
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("nexus.aspect_worker._extract_aspects_batch", boom)
        side = w._tuple_side
        claims, _ = side.claim_batch(park=False)
        side.process(claims)

        assert len(tuples.ops("release")) == 3, "all three claims released: no attempt counted"
        assert tuples.ops("nack") == [] and tuples.ops("ack") == []
        assert len(faults) == 1 and faults[0].startswith("host_resource_exhausted")
        assert w.self_fault() is not None and w.is_claiming_stopped()
        assert side.held() == []
        assert aw  # the latch is the existing one

    def test_release_held_claims_is_the_daemon_stop_sweep(self, tuple_env) -> None:  # noqa: ANN001
        tuples = _FakeTuples([_task_body(i) for i in range(2)])
        tuple_env.install(_FakeTupleDb(tuples))
        w = _tuple_worker()
        w._tuple_side.claim_batch(park=False)
        assert len(w._tuple_side.held()) == 2
        assert w.release_held_claims() == 2
        assert len(tuples.ops("release")) == 2 and w._tuple_side.held() == []
        assert w.release_held_claims() == 0


class TestTupleLoop:
    def _start(self, tuple_env, monkeypatch, *, tuples, mode="tuples", batch_size=5, **kw):  # noqa: ANN001
        if mode:
            monkeypatch.setenv("NX_ASPECT_QUEUE", mode)
        else:
            monkeypatch.delenv("NX_ASPECT_QUEUE", raising=False)
        db = _FakeTupleDb(tuples)
        tuple_env.install(db)
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects",
                            lambda content, source_path, collection, **k: _record_for(collection, source_path))
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects_batch",
                            lambda items, **k: [_record_for(c, s) for (c, s, *_r) in items])
        from nexus.aspect_worker import AspectExtractionWorker

        w = AspectExtractionWorker(
            poll_interval=0.3, batch_size=batch_size, tuple_options={"park_timeout_s": 1, **kw},
        )
        w.start()
        return w, db

    def test_tuples_mode_idle_parks_again_and_again(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        tuples = _FakeTuples()
        tuples.park_sleep = 0.05
        w, _db = self._start(tuple_env, monkeypatch, tuples=tuples)
        try:
            time.sleep(1.0)
        finally:
            w.stop(timeout=5)
        assert len(tuples.ops("in_")) >= 5, "slot 0 parks again and again"

    def test_a_stale_table_value_does_not_change_the_worker_cadence(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        """nexus-bpikw step A: the variable no longer reaches the worker. With a
        leftover NX_ASPECT_QUEUE=table in the environment it still parks slot 0,
        as with the variable unset."""
        tuples = _FakeTuples()
        w, _db = self._start(tuple_env, monkeypatch, tuples=tuples, mode="table")
        try:
            time.sleep(0.9)
        finally:
            w.stop(timeout=5)
        assert len(tuples.ops("in_")) >= 5, "slot 0 parks again and again"

    def test_a_stale_table_value_still_drains_leftover_tuple_tasks(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        tuples = _FakeTuples([_task_body(i) for i in range(3)])
        w, db = self._start(tuple_env, monkeypatch, tuples=tuples, mode="table")
        try:
            _wait_until(lambda: len(db.completed) == 3, timeout=5)
        finally:
            w.stop(timeout=5)

    def test_an_engine_without_the_template_logs_once_and_skips_tuple_claiming(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.db.t2.http_tuple_store import UnknownSubspaceError

        tuples = _FakeTuples()
        tuples.raise_on["inp"] = UnknownSubspaceError("aspects")
        w, _db = self._start(tuple_env, monkeypatch, tuples=tuples)
        try:
            time.sleep(0.8)
        finally:
            w.stop(timeout=5)
        assert tuple_env.events.count("aspect_worker_tuples_unsupported_by_engine") == 1
        assert len(tuples.calls) == 1, "one request, then none: develop stays usable on an older engine"


class TestTupleLoopFailureAndShortResults:
    def test_a_failed_tuple_claim_in_tuples_mode_retries_quickly_not_on_the_poll_interval(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.aspect_worker import AspectExtractionWorker

        monkeypatch.setenv("NX_ASPECT_QUEUE", "tuples")
        monkeypatch.setattr("nexus.aspect_worker._TUPLE_CLAIM_RETRY_S", 0.05)
        tuples = _FakeTuples()
        tuples.raise_on["inp"] = RuntimeError("engine blip")
        tuple_env.install(_FakeTupleDb(tuples))
        w = AspectExtractionWorker(poll_interval=30.0, tuple_options={"park_timeout_s": 1})
        w.start()
        try:
            _wait_until(lambda: len(tuples.ops("inp")) >= 6, timeout=3)
        finally:
            w.stop(timeout=5)

    def test_an_extractor_that_returns_fewer_results_than_claims_releases_the_rest(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        tuples = _FakeTuples([_task_body(i) for i in range(3)])
        tuple_env.install(_FakeTupleDb(tuples))
        monkeypatch.setattr(
            "nexus.aspect_worker._extract_aspects_batch",
            lambda items, **kw: [_record_for(c, s) for (c, s, *_r) in items][:1],
        )
        side = _tuple_worker()._tuple_side
        claims, _ = side.claim_batch(park=False)
        side.process(claims)
        assert len(tuples.ops("release")) == 2 and len(tuples.ops("persist")) == 1
        assert side.held() == []


class TestEngineHandlersFollowTheClaims:
    """nexus-wl9pk: the daemon's engine-unreachable clock runs off the worker's
    claim round trips, so the loop must call the failure handler on a failed claim
    and the contact handler on an answered one. Engine-free (fake tuple store)."""

    def test_a_failed_claim_calls_the_failure_handler_and_an_answered_claim_the_contact_handler(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        from nexus.aspect_worker import AspectExtractionWorker

        monkeypatch.setattr("nexus.aspect_worker._TUPLE_CLAIM_RETRY_S", 0.05)
        tuples = _FakeTuples()
        tuples.raise_on["inp"] = RuntimeError("engine blip")
        tuple_env.install(_FakeTupleDb(tuples))
        failures: list[int] = []
        contacts: list[int] = []
        w = AspectExtractionWorker(poll_interval=30.0, tuple_options={"park_timeout_s": 1})
        w.set_engine_failure_handler(lambda: failures.append(1))
        w.set_engine_contact_handler(lambda: contacts.append(1))
        w.start()
        try:
            _wait_until(lambda: len(failures) >= 2, timeout=3)
            assert contacts == [], "no claim has been answered while the engine is failing"
            tuples.raise_on.clear()
            _wait_until(lambda: len(contacts) >= 1, timeout=3)
        finally:
            w.stop(timeout=5)


class TestTupleBatchPath:
    """The batch arm of the tuple side, engine-free (fake tuple store). One claim
    batch of several tasks takes ``extract_aspects_batch`` once; a batch that mixes
    extractor configs falls through to one ``extract_aspects`` call per row."""

    def _run(self, tuple_env, monkeypatch, bodies, batch_size):  # noqa: ANN001
        from nexus.aspect_worker import AspectExtractionWorker

        tuples = _FakeTuples(bodies)
        tuples.park_sleep = 0.05
        db = _FakeTupleDb(tuples)
        tuple_env.install(db)
        batch_calls: list[int] = []
        single_calls: list[str] = []

        def record(collection, source_path):  # noqa: ANN001, ANN202
            # rdr__ rows are file-routed: a record without source_uri is dropped as
            # unattributable (nexus-r0kum), so the fake stamps one as the extractor would.
            import dataclasses

            return dataclasses.replace(
                _record_for(collection, source_path), source_uri=f"file://{source_path}",
            )

        def fake_batch(items, *_args, **_kwargs):  # noqa: ANN001, ANN202
            batch_calls.append(len(items))
            return [record(c, s) for (c, s, *_r) in items]

        def fake_single(content, source_path, collection, **_kw):  # noqa: ANN001, ANN202
            single_calls.append(source_path)
            return record(collection, source_path)

        monkeypatch.setattr("nexus.aspect_worker._extract_aspects_batch", fake_batch)
        monkeypatch.setattr("nexus.aspect_worker._extract_aspects", fake_single)
        # 1 s park: the loop exits within the wait below once every task is done.
        w = AspectExtractionWorker(
            poll_interval=0.05, batch_size=batch_size, tuple_options={"park_timeout_s": 1},
        )
        w.start()
        try:
            _wait_until(lambda: len(db.completed) == len(bodies), timeout=5)
        finally:
            w.stop(timeout=5)
        return batch_calls, single_calls

    def test_one_claim_batch_takes_the_batch_extractor_once(self, tuple_env, monkeypatch) -> None:  # noqa: ANN001
        bodies = [
            {"collection": "knowledge__delos", "source_path": f"/papers/p{i}.pdf",
             "doc_id": f"1.1.{i}", "content_hash": "h"}
            for i in range(5)
        ]
        batch_calls, single_calls = self._run(tuple_env, monkeypatch, bodies, batch_size=5)
        assert batch_calls == [5], "five tasks in one claim batch: one batch call covering all five"
        assert single_calls == [], "the single-paper path does not fire on a batch of five"

    def test_a_batch_mixing_extractor_configs_falls_through_to_one_call_per_row(
        self, tuple_env, monkeypatch,  # noqa: ANN001
    ) -> None:
        bodies = [
            {"collection": "knowledge__delos", "source_path": f"/papers/p{i}.pdf",
             "doc_id": f"1.1.{i}", "content_hash": "h"}
            for i in range(3)
        ] + [
            {"collection": "rdr__test-aaaaaaaa", "source_path": f"/rdrs/r{i}.md",
             "doc_id": f"1.2.{i}", "content_hash": "h"}
            for i in range(2)
        ]
        batch_calls, single_calls = self._run(tuple_env, monkeypatch, bodies, batch_size=5)
        assert batch_calls == [], "the batch extractor must not see two extractor configs"
        assert sorted(single_calls) == sorted(
            ["/papers/p0.pdf", "/papers/p1.pdf", "/papers/p2.pdf", "/rdrs/r0.md", "/rdrs/r1.md"]
        )
