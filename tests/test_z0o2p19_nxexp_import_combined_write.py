# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-z0o2p.19 (RDR-223 P2.9, client): the ``.nxexp`` import writes every chunk together with its
owner row through the catalog manifest routes, carrying the exported vectors.

Real engine substrate (``t2_service_env``): the properties under test (a chunk never lands without an
owner, the vectors stay byte-identical, a document reads ``complete``) live on the engine side of the
wire and a mocked client cannot stand in for them.

* Test Plan 9 (RDR-223): a multi-page file with scattered positions imported this way. Vectors
  byte-identical to the export, the engine embeds nothing, scattered positions end in manifest order,
  and a second import leaves the documents as they are (keep-existing, nexus-wbfpw.40).
* Test Plan 8 (RDR-223): the client dies after the first request, and after page 3. No chunk that was
  written is without an owner, documents whose last page landed are already ``complete``, and a rerun
  finishes the rest (a document this file left ``indexing`` or ``failed`` is resumed with the append
  form; any other document that owns chunks stays kept).
* The import makes no call to ``/v1/vectors/upsert-chunks`` (bead requirement 8).
* Sam's rulings of 2026-09-30: the exported vector replaces a stored one and the mismatches are
  reported; ``taxonomy__*`` is refused up front.
* A refused completion stamp leaves the fence ``indexing`` (RDR-223 client rule).
"""
from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import msgpack
import numpy as np
import pytest
from click.testing import CliRunner

import nexus.catalog.http_catalog_client as hcc
import nexus.db.http_vector_client as hvc
import nexus.exporter as exporter_mod
from nexus.catalog.factory import make_catalog_reader, make_catalog_writer
from nexus.catalog.multi_document_write import MultiDocumentImportWriter
from nexus.catalog.tumbler import Tumbler
from nexus.corpus import index_model_for_collection
from nexus.cli import main
from nexus.db.http_vector_client import HttpVectorClient
from nexus.db.limits import QUOTAS
from nexus.errors import BatchWriteFailedError, NexusError
from nexus.exporter import (
    _document_completion_hash,
    _file_sha256,
    _locate_owner_group,
    _note_source_evidence,
    _resolve_export_owners,
    _whole_source,
    export_collection,
    import_collection,
)
from tests._chunk_seed import seed_chunks_direct
from tests._catalog_fixture_ops import register_seed_collections

_MODEL = "bge-base-en-v15-768"
_DIM = 768
_PAGE = 7
_DATA_PATHS = ("/manifest/write_many", "/manifest/append", "/manifest/append_many")


def _coll(name: str) -> str:
    return f"code__z0o2p19-{name}__{_MODEL}__v1"


def _chash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _vec(seed: int) -> np.ndarray:
    return np.random.default_rng(seed).standard_normal(_DIM).astype(np.float32)


def _write_nxexp(path: Path, collection: str, records: list[dict], *, model: str = _MODEL) -> None:
    header = {
        "format_version": 1, "collection_name": collection,
        "database_type": collection.split("__")[0], "embedding_model": model,
        "record_count": len(records), "embedding_dim": _DIM,
        "exported_at": "2026-01-01T00:00:00+00:00", "pipeline_version": "nexus-1",
    }
    with open(path, "wb") as f:
        f.write(json.dumps(header).encode() + b"\n")
        with gzip.GzipFile(fileobj=f, mode="wb") as gz:
            for r in records:
                gz.write(msgpack.packb(r, use_bin_type=True))


def _read_nxexp(path: Path) -> list[dict]:
    with open(path, "rb") as f:
        f.readline()
        with gzip.GzipFile(fileobj=f) as gz:
            return list(msgpack.Unpacker(gz, raw=False))


def _shaped_file(collection: str, docs: int = 8, seed: int = 19):
    """A multi-page file: several documents of 1 to 7 chunks each, positions scattered (not
    contiguous, with gaps), every record carrying an ``owner`` and a vector that is NOT what the
    engine's embedder would produce (so a re-embed cannot pass for a passthrough), records in chash
    order so a document's chunks land on different pages.

    Returns ``(records, expected)``; ``expected`` maps a document's source_uri to its chashes in
    position order."""
    rng = np.random.default_rng(seed)
    records: list[dict] = []
    expected: dict[str, list[str]] = {}
    for d in range(docs):
        uri = f"file:///z0o2p19/{collection}/mod{d}.py"
        rows: list[tuple[int, str]] = []
        for k in range(1 + (d % 6) + (1 if d >= 6 else 0)):
            text = f"z0o2p19 module {d} chunk {k} body"
            chash = _chash(text)
            position = k * 3 + (d % 2)
            records.append({
                "id": chash, "document": text,
                "metadata": {"chunk_text_hash": chash, "source_path": f"/z0o2p19/mod{d}.py"},
                "embedding": rng.standard_normal(_DIM).astype(np.float32).tobytes(),
                "owner": {"source_uri": uri, "title": f"mod{d}.py", "content_type": "code",
                          "position": position},
            })
            rows.append((position, chash))
        expected[uri] = [c for _, c in sorted(rows)]
    records.sort(key=lambda r: r["id"])
    return records, expected


def _page_of_each_doc(records: list[dict], page: int = _PAGE) -> dict[str, tuple[int, int]]:
    """``uri -> (first page, last page)`` of a document's records, pages of *page* records."""
    out: dict[str, tuple[int, int]] = {}
    for i, r in enumerate(records):
        u = r["owner"]["source_uri"]
        lo, hi = out.get(u, (i // page, i // page))
        out[u] = (min(lo, i // page), max(hi, i // page))
    return out


@pytest.fixture
def small_pages(monkeypatch):
    monkeypatch.setattr(
        "nexus.exporter.QUOTAS", dataclasses.replace(QUOTAS, MAX_RECORDS_PER_WRITE=_PAGE))


def _record_combined_writes(monkeypatch) -> list[tuple[str, dict, list[str]]]:
    """``(route, result, doc ids)`` of every combined write (the engine's counters live in the result)."""
    seen: list[tuple[str, dict, list[str]]] = []
    for name in ("write_manifest_many", "append_manifest_many"):
        real = getattr(hcc.HttpCatalogClient, name)

        def _wrap(self, docs, *a, _real=real, _name=name, **kw):
            out = _real(self, docs, *a, **kw)
            seen.append((_name, out, [d for d, _ in docs]))
            return out

        monkeypatch.setattr(hcc.HttpCatalogClient, name, _wrap)
    return seen


def _manifest(reader, doc_id: str) -> list[tuple[int, str]]:
    return [(r.position, r.chash) for r in reader.get_manifest(doc_id)]


def _stored_vectors(client, tmp_path: Path, coll: str) -> dict[str, bytes]:
    out = tmp_path / f"stored-{coll[-12:]}-{len(list(tmp_path.iterdir()))}.nxexp"
    export_collection(db=client, collection_name=coll, output_path=out)
    return {r["id"]: r["embedding"] for r in _read_nxexp(out)}


class _ClientDied(Exception):
    """The simulated death of the client."""


def _die_at_data_request(monkeypatch, n: int) -> None:
    """Raise :class:`_ClientDied` at the (n+1)-th data request (catalog or vector write)."""
    seen = {"n": 0}

    def _tick(path: str) -> None:
        seen["n"] += 1
        if seen["n"] > n:
            raise _ClientDied(f"client died before data request {seen['n']}")

    real_cat_post = hcc.HttpCatalogClient._post
    real_vec_post = hvc._post

    def _cat_post(self, path, body=None, **kw):
        if path in _DATA_PATHS:
            _tick(path)
        return real_cat_post(self, path, body, **kw)

    def _vec_post(path, body, **kw):
        if path.endswith("/upsert-chunks"):
            _tick(path)
        return real_vec_post(path, body, **kw)

    monkeypatch.setattr(hcc.HttpCatalogClient, "_post", _cat_post)
    monkeypatch.setattr(hvc, "_post", _vec_post)


def _die_at_page(monkeypatch, n: int) -> None:
    """Raise :class:`_ClientDied` when the import starts its (n+1)-th page: pages 1..n completed."""
    real = exporter_mod._OwnerImport.flush
    seen = {"n": 0}

    def _flush(self, page):
        seen["n"] += 1
        if seen["n"] > n:
            raise _ClientDied(f"client died before page {seen['n']}")
        return real(self, page)

    monkeypatch.setattr(exporter_mod._OwnerImport, "flush", _flush)


# ── Test Plan 9 ─────────────────────────────────────────────────────────────


def test_scattered_multi_page_import_keeps_vectors_positions_and_completes_every_document(
    t2_service_env, tmp_path, small_pages, monkeypatch,
):
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("shape")
    records, expected = _shaped_file(dst)
    f = tmp_path / "shape.nxexp"
    _write_nxexp(f, dst, records)
    spans = _page_of_each_doc(records)
    assert any(lo != hi for lo, hi in spans.values()), "the fixture must span pages"
    writes = _record_combined_writes(monkeypatch)

    result = import_collection(db=client, input_path=f, target_collection=dst)

    assert (result["imported_count"], result["owned_count"], result["skipped_count"]) == (
        len(records), len(records), 0), result
    # The engine embedded nothing and stored every supplied vector.
    assert writes, "the import must go through the combined routes"
    assert sum(int(r.get("embed_embedded") or 0) for _, r, _ in writes) == 0
    assert sum(int(r.get("vectors_supplied") or 0) for _, r, _ in writes) == len(records)
    assert result["vector_mismatches"] == 0
    # Vectors byte-identical to the file.
    assert {r["id"]: r["embedding"] for r in records} == _stored_vectors(client, tmp_path, dst)
    # Scattered positions end in manifest order, and every document reads complete.
    for uri, chashes in expected.items():
        entry = reader.by_source_uri(uri)
        assert entry is not None, uri
        rows = _manifest(reader, str(entry.tumbler))
        assert [c for _, c in rows] == chashes, uri
        positions = [p for p, _ in rows]
        assert positions == sorted(positions) and len(set(positions)) == len(positions)
        assert entry.index_state == "complete", (uri, entry.index_state)

    # A second import leaves the documents as they are: keep-existing skips every record.
    n_writes = len(writes)
    again = import_collection(db=client, input_path=f, target_collection=dst)
    assert again["imported_count"] == 0 and again["skipped_count"] == len(records), again
    assert again["owned_count"] == len(records) and again["unowned_count"] == 0, again
    assert len(writes) == n_writes, "a second import must write nothing"
    for uri, chashes in expected.items():
        entry = reader.by_source_uri(uri)
        assert [c for _, c in _manifest(reader, str(entry.tumbler))] == chashes


def test_each_document_is_swept_and_stamped_on_its_own_last_page_not_at_the_end(
    t2_service_env, tmp_path, small_pages, monkeypatch,
):
    """The prepass tells the importer each document's record count, so the stamp rides that
    document's last request. Observed from outside: a record of the stream's LAST page is still to
    come, yet a document whose records all came earlier is already complete."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("lastpage")
    records, expected = _shaped_file(dst)
    f = tmp_path / "lastpage.nxexp"
    _write_nxexp(f, dst, records)
    spans = _page_of_each_doc(records)
    last_page = max(hi for _, hi in spans.values())
    early = [u for u, (_, hi) in spans.items() if hi < last_page]
    assert early and any(hi == last_page for _, hi in spans.values()), "non-vacuity"

    _die_at_page(monkeypatch, last_page)          # pages 0..last_page-1 complete, then the client dies
    with pytest.raises(_ClientDied):
        import_collection(db=client, input_path=f, target_collection=dst)
    for uri in early:
        assert reader.by_source_uri(uri).index_state == "complete", uri
    for uri, (_, hi) in spans.items():
        if hi == last_page:
            assert reader.by_source_uri(uri).index_state != "complete", uri


def test_import_makes_no_upsert_chunks_call(t2_service_env, tmp_path, small_pages, monkeypatch):
    client = HttpVectorClient(tenant=t2_service_env)
    dst = _coll("noupsert")
    records, _ = _shaped_file(dst, docs=4)
    f = tmp_path / "noupsert.nxexp"
    _write_nxexp(f, dst, records)
    vector_paths: list[str] = []
    catalog_paths: list[str] = []
    real_vec_post = hvc._post
    real_cat_post = hcc.HttpCatalogClient._post

    def _vec_spy(path, body, **kw):
        vector_paths.append(path)
        return real_vec_post(path, body, **kw)

    def _cat_spy(self, path, body=None, **kw):
        catalog_paths.append(path)
        return real_cat_post(self, path, body, **kw)

    monkeypatch.setattr(hvc, "_post", _vec_spy)
    monkeypatch.setattr(hcc.HttpCatalogClient, "_post", _cat_spy)
    import_collection(db=client, input_path=f, target_collection=dst)
    assert not [p for p in vector_paths if p.endswith("/upsert-chunks")], vector_paths
    assert set(catalog_paths) & set(_DATA_PATHS), (
        "the spies saw no combined write: they are not watching the import")


# ── Test Plan 8, and resume ─────────────────────────────────────────────────


@pytest.mark.parametrize("dies_after", ["first request", "page 3"])
@pytest.mark.parametrize("fence", ["failed", "indexing"])
def test_client_death_leaves_no_ownerless_chunk_and_a_rerun_finishes_the_documents(
    t2_service_env, tmp_path, small_pages, monkeypatch, dies_after, fence,
):
    """``fence``: a Python exception makes the importer mark its open documents ``failed``; a SIGKILL
    leaves them ``indexing``. The rerun resumes both."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll(f"death-{dies_after.split()[0]}-{fence}")
    records, expected = _shaped_file(dst)
    f = tmp_path / "death.nxexp"
    _write_nxexp(f, dst, records)
    all_chashes = [r["id"] for r in records]
    spans = _page_of_each_doc(records)
    if fence == "indexing":
        monkeypatch.setattr(MultiDocumentImportWriter, "abort", lambda self, error: None)

    with monkeypatch.context() as m:
        if dies_after == "page 3":
            _die_at_page(m, 3)
        else:
            _die_at_data_request(m, 1)
        with pytest.raises(_ClientDied):
            import_collection(db=client, input_path=f, target_collection=dst)

    stored = client.existing_ids(dst, all_chashes)
    assert stored, "non-vacuity: what the dead client wrote must have landed"
    owned: set[str] = set()
    states: dict[str, str | None] = {}
    for uri in expected:
        entry = reader.by_source_uri(uri)
        if entry is not None:
            owned |= {c for _, c in _manifest(reader, str(entry.tumbler))}
            states[uri] = entry.index_state
    assert stored <= owned, f"{len(stored - owned)} chunk(s) the dead client wrote have no owner"
    if dies_after == "page 3":
        done = {u for u, (_, hi) in spans.items() if hi < 3}
        assert done and done < set(expected), "non-vacuity: some documents finished, some did not"
        assert {u for u, s in states.items() if s == "complete"} == done, states
        open_docs = set(expected) - done
        assert {states.get(u) for u in open_docs} <= {fence, None, ""}, states
    else:
        assert "complete" not in states.values()

    # The rerun's FIRST request already leaves every stored chunk owned: a document this file left
    # indexing/failed is finished with the append form, never replaced (a replace would drop its dead
    # run's rows for the pages the rerun has not reached yet).
    with monkeypatch.context() as m:
        _die_at_data_request(m, 1)
        with pytest.raises(_ClientDied):
            import_collection(db=client, input_path=f, target_collection=dst)
    stored = client.existing_ids(dst, all_chashes)
    owned = set()
    for uri in expected:
        entry = reader.by_source_uri(uri)
        if entry is not None:
            owned |= {c for _, c in _manifest(reader, str(entry.tumbler))}
    assert stored <= owned, f"{len(stored - owned)} stored chunk(s) lost their owner during the rerun"

    # ...and a full rerun finishes everything.
    rerun = import_collection(db=client, input_path=f, target_collection=dst)
    assert rerun["unowned_count"] == 0, rerun
    for uri, chashes in expected.items():
        entry = reader.by_source_uri(uri)
        assert [c for _, c in _manifest(reader, str(entry.tumbler))] == chashes, uri
        assert entry.index_state == "complete", (uri, entry.index_state)
    assert {r["id"]: r["embedding"] for r in records} == _stored_vectors(client, tmp_path, dst)


@pytest.mark.parametrize("state,hash_is_file,resumes", [
    ("indexing", True, True),
    ("failed", True, True),
    ("indexing", False, False),
    ("failed", False, False),
    ("complete", True, False),
    ("complete", False, False),
])
def test_only_a_document_this_file_left_unfinished_is_resumed_any_other_that_owns_chunks_is_kept(
    t2_service_env, tmp_path, monkeypatch, state, hash_is_file, resumes,
):
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    cat = make_catalog_writer()
    owner = cat.register_owner("knowledge", "curator")
    dst = _coll(f"resume-{state}-{int(hash_is_file)}")
    uri = f"file:///z0o2p19/{dst}/resume.py"
    texts = [f"z0o2p19 resume chunk {i}" for i in range(4)]
    chashes = [_chash(t) for t in texts]
    records = [{
        "id": c, "document": t, "metadata": {"chunk_text_hash": c},
        "embedding": _vec(100 + i).tobytes(),
        "owner": {"source_uri": uri, "title": "resume.py", "content_type": "code", "position": i},
    } for i, (c, t) in enumerate(zip(chashes, texts))]
    f = tmp_path / "resume.nxexp"
    _write_nxexp(f, dst, records)
    # The earlier state: the document owns its first two chunks, with the fence in `state`.
    register_seed_collections(dst)
    doc = str(cat.register(owner=owner, title="resume.py", content_type="code",
                           physical_collection=dst, source_uri=uri))
    cat.write_manifest_many(
        [(doc, [{"chash": chashes[i], "position": i} for i in range(2)])], collection=dst,
        chunks=[{"chash": chashes[i], "text": texts[i], "metadata": {}} for i in range(2)])
    file_hash = _file_sha256(f)
    cat.begin_index_run(doc, file_hash if hash_is_file else "another-files-hash", "earlier-run", dst)
    if state == "failed":
        cat.fail_index_run(doc, "earlier failure")
    elif state == "complete":
        cat.complete_index_run(doc, file_hash if hash_is_file else "another-files-hash", 2)
    assert reader.resolve(doc).index_state == state
    writes = _record_combined_writes(monkeypatch)

    result = import_collection(db=client, input_path=f, target_collection=dst)

    if resumes:
        assert [p for p, _ in _manifest(reader, doc)] == [0, 1, 2, 3]
        assert [c for _, c in _manifest(reader, doc)] == chashes
        assert reader.resolve(doc).index_state == "complete"
        assert result["unowned_count"] == 0 and result["owned_count"] == 4, result
        assert [r for r in writes if r[0] == "write_manifest_many" and doc in r[2]] == [], (
            "a resumed document is finished with the append form, never the replacing write_many")
        assert any(r[0] == "append_manifest_many" and doc in r[2] for r in writes)
    else:
        assert [c for _, c in _manifest(reader, doc)] == chashes[:2], "the import changed a document it must keep"
        assert reader.resolve(doc).index_state == state
        assert not [r for r in writes if doc in r[2]], "no write of any kind reaches a kept document"
        assert result["unowned_count"] == 2 and result["skipped_count"] == 4, result
        assert client.existing_ids(dst, chashes[2:]) == set(), "a kept document's other chunks are not stored"


# ── The fence ───────────────────────────────────────────────────────────────


def test_a_refused_stamp_leaves_the_document_indexing_and_fails_the_import(
    t2_service_env, tmp_path, small_pages, monkeypatch,
):
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("refused")
    records, expected = _shaped_file(dst, docs=4)
    f = tmp_path / "refused.nxexp"
    _write_nxexp(f, dst, records)
    spans = _page_of_each_doc(records)
    victim_uri = next(u for u, (lo, hi) in spans.items() if hi > lo)      # stamps on an append
    victim: dict[str, str] = {}
    failed: list[str] = []
    real_fail = hcc.HttpCatalogClient.fail_index_run
    real_append = hcc.HttpCatalogClient.append_manifest_many

    def _append(self, docs, *a, **kw):
        # The engine is told a row count that cannot match the victim's manifest, so it refuses the stamp.
        if kw.get("complete"):
            skewed = {}
            for d, (h, n) in kw["complete"].items():
                e = reader.resolve(d)
                if e is not None and e.source_uri == victim_uri:
                    victim["doc"] = d
                    n += 1
                skewed[d] = (h, n)
            kw["complete"] = skewed
        return real_append(self, docs, *a, **kw)

    def _fail(self, doc_id, error):
        failed.append(doc_id)
        return real_fail(self, doc_id, error)

    monkeypatch.setattr(hcc.HttpCatalogClient, "append_manifest_many", _append)
    monkeypatch.setattr(hcc.HttpCatalogClient, "fail_index_run", _fail)
    with pytest.raises(NexusError, match=r"refus"):
        import_collection(db=client, input_path=f, target_collection=dst)

    assert victim, "non-vacuity: the victim's stamp was sent"
    assert reader.by_source_uri(victim_uri).index_state == "indexing"
    assert victim["doc"] not in failed, "a refused stamp leaves the fence as it was; it is not failed"
    others = [u for u in expected if u != victim_uri]
    assert others and all(reader.by_source_uri(u).index_state == "complete" for u in others)


def test_a_document_the_engine_fails_on_a_page_does_not_stop_the_others(
    t2_service_env, tmp_path, small_pages, monkeypatch,
):
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("pagefail")
    records, expected = _shaped_file(dst, docs=5)
    f = tmp_path / "pagefail.nxexp"
    _write_nxexp(f, dst, records)
    spans = _page_of_each_doc(records)
    # A document with rows on several pages: fail it on its second request.
    victim_uri = next(u for u, (lo, hi) in spans.items() if hi > lo)
    calls = {"n": 0, "doc": None}
    for name in ("write_manifest_many", "append_manifest_many"):
        real = getattr(hcc.HttpCatalogClient, name)

        def _wrap(self, docs, *a, _real=real, **kw):
            out = _real(self, docs, *a, **kw)
            for d, _rows in docs:
                e = reader.resolve(d)
                if e is not None and e.source_uri == victim_uri:
                    calls["n"] += 1
                    calls["doc"] = d
                    if calls["n"] == 2:
                        out = dict(out)
                        out["failed_doc_ids"] = [*out.get("failed_doc_ids", []), d]
            return out

        monkeypatch.setattr(hcc.HttpCatalogClient, name, _wrap)

    with pytest.raises(NexusError, match=r"document \d+(\.\d+)+") as exc:
        import_collection(db=client, input_path=f, target_collection=dst)

    assert str(calls["doc"]) in str(exc.value), "the failure names the document by tumbler"
    for uri in expected:
        state = reader.by_source_uri(uri).index_state
        if uri == victim_uri:
            assert state == "failed", state
        else:
            assert state == "complete", (uri, state)


# ── Positions ───────────────────────────────────────────────────────────────


def test_colliding_positions_keep_every_chunk_owned_and_leave_the_legitimate_ones_in_place(
    t2_service_env, tmp_path, small_pages,
):
    """Records of one document claiming a position already taken (a mixed-vintage file) go past the
    document's highest position, in arrival order. A legitimate record never moves, so the order the
    export recorded is what the manifest shows."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("collide")
    uri = f"file:///z0o2p19/{dst}/collide.py"
    claims = [0, 1, 2, 3, 1, 2]          # the last two collide with positions 1 and 2
    texts = [f"z0o2p19 collide chunk {k}" for k in range(len(claims))]
    records = [{
        "id": _chash(t), "document": t, "metadata": {"chunk_text_hash": _chash(t)},
        "embedding": _vec(200 + k).tobytes(),
        "owner": {"source_uri": uri, "title": "collide.py", "content_type": "code", "position": p},
    } for k, (t, p) in enumerate(zip(texts, claims))]
    records.sort(key=lambda r: r["id"])
    f = tmp_path / "collide.nxexp"
    _write_nxexp(f, dst, records)

    result = import_collection(db=client, input_path=f, target_collection=dst)

    assert result["owned_count"] == len(claims), result
    entry = reader.by_source_uri(uri)
    rows = dict(_manifest(reader, str(entry.tumbler)))
    assert len(rows) == len(claims) and entry.index_state == "complete"
    by_chash = {r["id"]: r["owner"]["position"] for r in records}
    arrival = [r["id"] for r in records]
    first_claim: dict[int, str] = {}
    colliders: list[str] = []
    for c in arrival:
        p = by_chash[c]
        if p in first_claim:
            colliders.append(c)
        else:
            first_claim[p] = c
    for p, c in first_claim.items():
        assert rows[p] == c, f"the legitimate chunk for position {p} moved"
    assert [rows[p] for p in sorted(rows) if p > 3] == colliders, "colliders go past the highest position, in arrival order"


def test_one_chash_at_two_positions_stamps_the_row_count_not_the_distinct_count(
    t2_service_env, tmp_path, monkeypatch,
):
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("tworows")
    uri = f"file:///z0o2p19/{dst}/tworows.py"
    text = "z0o2p19 the same text twice"
    chash = _chash(text)
    other = "z0o2p19 and one more"
    recs = [(chash, text, 0), (chash, text, 1), (_chash(other), other, 2)]
    records = [{
        "id": c, "document": t, "metadata": {"chunk_text_hash": c}, "embedding": _vec(300 + p).tobytes(),
        "owner": {"source_uri": uri, "title": "tworows.py", "content_type": "code", "position": p},
    } for c, t, p in recs]
    f = tmp_path / "tworows.nxexp"
    _write_nxexp(f, dst, records)
    # Two-record pages: the stamp rides an APPEND (page 2) and must count the three ROWS.
    monkeypatch.setattr(
        "nexus.exporter.QUOTAS", dataclasses.replace(QUOTAS, MAX_RECORDS_PER_WRITE=2))

    result = import_collection(db=client, input_path=f, target_collection=dst)

    assert not result["unowned_count"]
    entry = reader.by_source_uri(uri)
    rows = _manifest(reader, str(entry.tumbler))
    assert [c for _, c in rows] == [chash, chash, _chash(other)]
    assert entry.index_state == "complete", "three rows, two distinct chashes: the stamp counts rows"


# ── Sam's rulings ───────────────────────────────────────────────────────────


def test_the_exported_vector_replaces_a_stored_one_including_a_chash_another_document_shares(
    t2_service_env, tmp_path, small_pages,
):
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    cat = make_catalog_writer()
    owner = cat.register_owner("knowledge", "curator")
    dst = _coll("overwrite")
    uri_y = f"file:///z0o2p19/{dst}/y.py"
    shared_text, lone_text, fresh_text = "z0o2p19 shared by two", "z0o2p19 stored ownerless", "z0o2p19 brand new"
    shared, lone, fresh = _chash(shared_text), _chash(lone_text), _chash(fresh_text)
    # Stored before the import: `shared` owned by live document X, `lone` ownerless, both with
    # vectors that are NOT the file's.
    seed_chunks_direct(dst, [shared, lone], [shared_text, lone_text],
                       [{"chunk_text_hash": shared, "bib_year": 2020, "title": "x-title", "tags": "xtag",
                         "line_start": 5},
                        {"chunk_text_hash": lone}],
                       embeddings=[_vec(1).tolist(), _vec(2).tolist()])
    register_seed_collections(dst)
    doc_x = str(cat.register(owner=owner, title="x.py", content_type="code", physical_collection=dst,
                             source_uri=f"file:///z0o2p19/{dst}/x.py"))
    cat.write_manifest(doc_x, [{"chash": shared, "position": 0}], collection=dst)
    file_vecs = {shared: _vec(11), lone: _vec(12), fresh: _vec(13)}
    # nexus-6pfgb.18: the file's rows carry document keys (title, tags, ttl_days) and a position key
    # (line_start) the way an export of the last-writer row does.
    records = [{
        "id": c, "document": t,
        "metadata": {"chunk_text_hash": c, "title": "y-title", "tags": "ytag", "ttl_days": 9, "line_start": 99},
        "embedding": file_vecs[c].tobytes(),
        "owner": {"source_uri": uri_y, "title": "y.py", "content_type": "code", "position": p},
    } for p, (c, t) in enumerate([(shared, shared_text), (lone, lone_text), (fresh, fresh_text)])]
    f = tmp_path / "overwrite.nxexp"
    _write_nxexp(f, dst, records)

    result = import_collection(db=client, input_path=f, target_collection=dst)

    assert result["vector_mismatches"] == 2, result      # `shared` and `lone` differed; `fresh` was new
    assert result["owned_count"] == 3 and result["unowned_count"] == 0
    stored = _stored_vectors(client, tmp_path, dst)
    assert stored == {c: v.tobytes() for c, v in file_vecs.items()}, "every vector is the file's"
    assert [c for _, c in _manifest(reader, doc_x)] == [shared], "document X still owns the shared chunk"
    kept = client.get_collection(dst).get(ids=[shared], include=["metadatas"], sensitivity="include")["metadatas"][0]
    assert kept.get("bib_year") == 2020, "metadata is merged: a key the export omits survives on a shared chunk"
    # nexus-6pfgb.18: importing document Y restamps no document or position key on the row document X
    # owns; X keeps its title, tags and line span, and Y's ttl_days never lands.
    assert (kept.get("title"), kept.get("tags"), kept.get("line_start")) == ("x-title", "xtag", 5), kept
    assert "ttl_days" not in kept, kept
    # A row nobody else owns gets no document key either (the catalog entry the import registers holds
    # them). RDR-236 Phase 4 Step 1: nor a position key: its span (line_start) is the document's, on
    # document Y's manifest row for it.
    rows = client.get_collection(dst).get(ids=[lone, fresh], include=["metadatas"], sensitivity="include")["metadatas"]
    assert len(rows) == 2, "the unshared rows were not examined"
    for m in rows:
        assert not {"title", "tags", "ttl_days", "line_start"} & set(m), m
    doc_y = reader.by_source_uri(uri_y)
    spans = {r.chash: r.line_start for r in reader.get_manifest(str(doc_y.tumbler))}
    assert spans[lone] == 99 and spans[fresh] == 99, spans


def test_the_cli_says_how_many_stored_vectors_the_file_replaced(t2_service_env, tmp_path):
    client = HttpVectorClient(tenant=t2_service_env)
    dst = _coll("clivec")
    text = "z0o2p19 cli vector"
    chash = _chash(text)
    seed_chunks_direct(dst, [chash], [text], [{"chunk_text_hash": chash}], embeddings=[_vec(60).tolist()])
    f = tmp_path / "clivec.nxexp"
    _write_nxexp(f, dst, [{
        "id": chash, "document": text, "metadata": {"chunk_text_hash": chash},
        "embedding": _vec(61).tobytes(),
        "owner": {"source_uri": f"file:///z0o2p19/{dst}/c.py", "title": "c.py", "content_type": "code",
                  "position": 0}}])
    with patch("nexus.commands.store._t3", return_value=client):
        cli = CliRunner().invoke(main, ["store", "import", str(f), "-c", dst])
    assert cli.exit_code == 0, cli.output
    assert "1 stored vector differed from the file's and was replaced by it" in cli.output, cli.output


def test_a_skipped_record_still_gets_its_owner_and_keeps_the_stored_vector(
    t2_service_env, tmp_path,
):
    """--skip-existing: a chunk stored earlier without an owner gains one; its payload is not sent, so
    the stored vector stays (the file's vector replaces only what is written with a payload)."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("skipowner")
    uri = f"file:///z0o2p19/{dst}/skip.py"
    text = "z0o2p19 stored without an owner"
    chash = _chash(text)
    seed_chunks_direct(dst, [chash], [text], [{"chunk_text_hash": chash}], embeddings=[_vec(40).tolist()])
    assert client.existing_ids(dst, [chash]) == {chash}
    f = tmp_path / "skip.nxexp"
    _write_nxexp(f, dst, [{
        "id": chash, "document": text, "metadata": {"chunk_text_hash": chash},
        "embedding": _vec(41).tobytes(),
        "owner": {"source_uri": uri, "title": "skip.py", "content_type": "code", "position": 0}}])

    result = import_collection(db=client, input_path=f, target_collection=dst, skip_existing=True)

    assert (result["imported_count"], result["skipped_count"], result["owned_count"]) == (0, 1, 1), result
    entry = reader.by_source_uri(uri)
    assert [c for _, c in _manifest(reader, str(entry.tumbler))] == [chash]
    assert entry.index_state == "complete"
    assert _stored_vectors(client, tmp_path, dst) == {chash: _vec(40).tobytes()}


def test_a_taxonomy_target_is_refused_up_front_before_anything_is_written(t2_service_env, tmp_path, monkeypatch):
    client = HttpVectorClient(tenant=t2_service_env)
    dst = "taxonomy__z0o2p19_centroids"
    f = tmp_path / "tax.nxexp"
    _write_nxexp(f, dst, [{
        "id": "topic-1", "document": "", "metadata": {}, "embedding": _vec(50).tobytes()}])
    posts: list[str] = []
    real_vec_post = hvc._post
    monkeypatch.setattr(hvc, "_post", lambda path, body, **kw: (posts.append(path), real_vec_post(path, body, **kw))[1])
    real_cat_post = hcc.HttpCatalogClient._post
    monkeypatch.setattr(hcc.HttpCatalogClient, "_post",
                        lambda self, path, body=None, **kw: (posts.append(path), real_cat_post(self, path, body, **kw))[1])

    with pytest.raises(NexusError, match="not supported.*Nothing was written"):
        import_collection(db=client, input_path=f, target_collection=dst)

    assert not [p for p in posts if "upsert" in p or "manifest" in p or "register" in p], posts


def test_the_engine_embedding_anyway_fails_the_import_loudly(t2_service_env, tmp_path, small_pages, monkeypatch):
    """If the engine re-embeds although every chunk carried its vector, the byte-identical property
    is gone; the import must not report success."""
    client = HttpVectorClient(tenant=t2_service_env)
    dst = _coll("embeds")
    records, _ = _shaped_file(dst, docs=2)
    f = tmp_path / "embeds.nxexp"
    _write_nxexp(f, dst, records)
    real = hcc.HttpCatalogClient.write_manifest_many

    def _lying(self, docs, *a, **kw):
        out = dict(real(self, docs, *a, **kw))
        out["embed_embedded"] = 1
        return out

    monkeypatch.setattr(hcc.HttpCatalogClient, "write_manifest_many", _lying)
    with pytest.raises(BatchWriteFailedError, match="embedded 1 chunk"):
        import_collection(db=client, input_path=f, target_collection=dst)


# ── The gate-xr789 shape ────────────────────────────────────────────────────


def test_gate_xr789_shaped_import_owns_chunks_already_stored_ownerless_across_several_pages(
    t2_service_env, tmp_path, small_pages,
):
    """The shape conexus-sdyq reported (T2 review-460161aa2): a code collection whose owner segment
    is a slug, every chunk already stored with no manifest row, records carrying only a legacy
    ``meta.doc_id`` that names a live document, a tombstoned one or none at all, re-imported with
    --skip-existing, documents larger than a page. Every chunk ends owned and every document
    complete, and the stored vectors are untouched (skip-existing sends no payload)."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    cat = make_catalog_writer()
    owner = cat.register_owner("knowledge", "curator")
    dst = f"code__z0o2p19slug-2ad2825c__{_MODEL}__v1"
    cat.register_collection(dst, content_type="code", owner_id="z0o2p19slug-2ad2825c", embedding_model=_MODEL, model_version="v1")
    live = str(cat.register(owner=owner, title="live legacy", content_type="code", physical_collection=dst,
                            source_uri=f"file:///z0o2p19/{dst}/live.py"))
    dead = str(cat.register(owner=owner, title="dead legacy", content_type="code", physical_collection=dst,
                            source_uri=f"file:///z0o2p19/{dst}/dead.py"))
    cat.delete_document(dead)
    plan = {live: 9, dead: 8, "1.99999.19": 5}
    records, by_doc = [], {}
    stored: dict[str, bytes] = {}
    for n, (doc_id, count) in enumerate(plan.items()):
        for i in range(count):
            text = f"z0o2p19 xr789 {n} chunk {i}"
            c = _chash(text)
            seed_chunks_direct(dst, [c], [text], [{"chunk_text_hash": c}], embeddings=[_vec(700 + n * 20 + i).tolist()])
            stored[c] = _vec(700 + n * 20 + i).tobytes()
            by_doc.setdefault(doc_id, []).append(c)
            records.append({"id": c, "document": text,
                            "metadata": {"chunk_text_hash": c, "doc_id": doc_id, "chunk_index": i},
                            "embedding": _vec(9000 + n * 20 + i).tobytes()})
    records.sort(key=lambda r: r["id"])
    f = tmp_path / "xr789.nxexp"
    _write_nxexp(f, dst, records)
    assert client.existing_ids(dst, list(stored)) == set(stored), "non-vacuity: stored, ownerless"

    result = import_collection(db=client, input_path=f, target_collection=dst, skip_existing=True)

    assert (result["imported_count"], result["skipped_count"]) == (0, len(records)), result
    assert result["owned_count"] == len(records) and result["unowned_count"] == 0
    assert [c for _, c in _manifest(reader, live)] == by_doc[live], "the live document keeps chunk_index order"
    assert reader.resolve(live).index_state == "complete"
    for orig in (dead, "1.99999.19"):
        entry = reader.by_source_uri(f"nxexp://{dst}/{f.name}#{orig}")
        assert entry is not None, orig
        assert [c for _, c in _manifest(reader, str(entry.tumbler))] == by_doc[orig]
        assert entry.index_state == "complete"
    assert _stored_vectors(client, tmp_path, dst) == stored, "skip-existing sent no payload: vectors untouched"


# ── Fix round 3 (nexus-z0o2p.19) ────────────────────────────────────────────


def _a_dead_run_left(cat, dst: str, name: str, state: str, file_hash: str, n_owned: int = 2):
    """A document of the file that already owns its first *n_owned* chunks, its fence in *state*."""
    owner = cat.register_owner("knowledge", "curator")
    uri = f"file:///z0o2p19/{dst}/{name}.py"
    texts = [f"z0o2p19 {name} chunk {i}" for i in range(4)]
    chashes = [_chash(t) for t in texts]
    register_seed_collections(dst)
    doc = str(cat.register(owner=owner, title=f"{name}.py", content_type="code",
                           physical_collection=dst, source_uri=uri))
    cat.write_manifest_many(
        [(doc, [{"chash": chashes[i], "position": i} for i in range(n_owned)])], collection=dst,
        chunks=[{"chash": chashes[i], "text": texts[i], "metadata": {}} for i in range(n_owned)])
    cat.begin_index_run(doc, file_hash, "earlier-run", dst)
    if state == "failed":
        cat.fail_index_run(doc, "earlier failure")
    elif state == "complete":
        cat.complete_index_run(doc, file_hash, n_owned)
    records = [{
        "id": c, "document": t, "metadata": {"chunk_text_hash": c}, "embedding": _vec(400 + i).tobytes(),
        "owner": {"source_uri": uri, "title": f"{name}.py", "content_type": "code", "position": i},
    } for i, (c, t) in enumerate(zip(chashes, texts))]
    return doc, records


@pytest.mark.parametrize("state,unfinished", [("indexing", True), ("failed", True), ("complete", False)])
def test_a_kept_document_is_described_by_what_it_is_not_always_as_a_different_chunk_list(
    t2_service_env, tmp_path, monkeypatch, state, unfinished,
):
    """A document another run left ``indexing`` or ``failed`` (a different export, an index run) is kept
    by the same rule as a finished one, but it is not "a document with a different chunk list": it is
    unfinished. The message says so and what the user can do."""
    client = HttpVectorClient(tenant=t2_service_env)
    cat = make_catalog_writer()
    dst = _coll(f"keptmsg-{state}")
    f = tmp_path / "keptmsg.nxexp"
    doc, records = _a_dead_run_left(cat, dst, "keptmsg", state, "another-exports-hash")
    _write_nxexp(f, dst, records)
    instances: list = []
    real_finish = exporter_mod._OwnerImport.finish

    def _spy(self):
        instances.append(self)
        return real_finish(self)

    monkeypatch.setattr(exporter_mod._OwnerImport, "finish", _spy)
    with patch("nexus.commands.store._t3", return_value=client):
        cli = CliRunner().invoke(main, ["store", "import", str(f), "-c", dst])
    assert cli.exit_code == 0, cli.output
    out = " ".join(cli.output.split())
    if unfinished:
        assert "left unfinished by another run" in out, out
        assert "already exist with a different chunk list" not in out, out
    else:
        assert "already exist with a different chunk list" in out, out
        assert "left unfinished" not in out, out
    assert f"nx store delete -c {dst} --title keptmsg.py" in out, out
    (owner_import,) = instances
    assert all(not k["file"] and not k["existing"] for k in owner_import._kept.values()), (
        "a kept document's chash sets are released once all its records have been seen")


def test_two_owner_groups_that_resolve_to_one_document_are_one_document_with_the_combined_count(
    t2_service_env, tmp_path, monkeypatch,
):
    """A document in another collection is COPIED into the target under ``nxexp://<target>/<uri>``. A
    file that also names that qualified identity literally has two owner groups resolving to ONE
    document. Its total is the sum: stamping it complete at the first group's count and then failing
    the second group's rows would flip a complete document to failed."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    cat = make_catalog_writer()
    owner = cat.register_owner("knowledge", "curator")
    dst, src = _coll("twogroups"), _coll("twogroups-src")
    uri_a = f"file:///z0o2p19/{src}/two.py"
    register_seed_collections(src)
    cat.register(owner=owner, title="two.py", content_type="code", physical_collection=src, source_uri=uri_a)
    qualified = f"nxexp://{dst}/{uri_a}"
    texts = [f"z0o2p19 two groups chunk {i}" for i in range(6)]
    records = []
    for i, t in enumerate(texts):
        records.append({
            "id": _chash(t), "document": t, "metadata": {"chunk_text_hash": _chash(t)},
            "embedding": _vec(500 + i).tobytes(),
            "owner": {"source_uri": uri_a if i < 3 else qualified, "title": "two.py",
                      "content_type": "code", "position": i}})
    records.sort(key=lambda r: r["id"])
    f = tmp_path / "twogroups.nxexp"
    _write_nxexp(f, dst, records)
    monkeypatch.setattr(
        "nexus.exporter.QUOTAS", dataclasses.replace(QUOTAS, MAX_RECORDS_PER_WRITE=2))
    failed: list[str] = []
    real_fail = hcc.HttpCatalogClient.fail_index_run
    monkeypatch.setattr(hcc.HttpCatalogClient, "fail_index_run",
                        lambda self, d, e: (failed.append(d), real_fail(self, d, e))[1])

    result = import_collection(db=client, input_path=f, target_collection=dst)

    assert not failed
    assert (result["owned_count"], result["unowned_count"]) == (6, 0), result
    entry = reader.by_source_uri(qualified)
    assert entry is not None and entry.index_state == "complete"
    assert sorted(c for _, c in _manifest(reader, str(entry.tumbler))) == sorted(r["id"] for r in records)


def test_the_summary_and_the_cli_report_documents_whose_replaced_chunks_were_not_swept(
    t2_service_env, tmp_path, monkeypatch,
):
    """The engine's sweep fails open: the document reads complete and its superseded chunks stay. The
    import says so instead of summing the count and dropping it."""
    client = HttpVectorClient(tenant=t2_service_env)
    dst = _coll("sweepskip")
    records, _ = _shaped_file(dst, docs=3)
    f = tmp_path / "sweepskip.nxexp"
    _write_nxexp(f, dst, records)
    real = hcc.HttpCatalogClient.write_manifest_many

    def _skipping(self, docs, *a, **kw):
        out = dict(real(self, docs, *a, **kw))
        out["sweep_skipped"] = int(out.get("sweep_skipped") or 0) + 1
        return out

    monkeypatch.setattr(hcc.HttpCatalogClient, "write_manifest_many", _skipping)
    with patch("nexus.commands.store._t3", return_value=client):
        cli = CliRunner().invoke(main, ["store", "import", str(f), "-c", dst])
    assert cli.exit_code == 0, cli.output
    out = " ".join(cli.output.split())
    assert "could not be swept" in out and "nx t3 gc" in out, out


def test_a_legacy_local_target_is_written_with_the_model_it_is_registered_with(t2_service_env, tmp_path):
    """A two-segment name carries no model. Its export header holds the prefix-based guess (what
    ``export_collection`` writes), which in a local install is not the model the collection is
    registered with, and the engine compares the request's ``embedding_model`` with the registered
    one. The import must send the registered model, or the first request is refused."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = "knowledge__z0o2p19-legacy-model"
    guess = index_model_for_collection(dst)
    assert guess != _MODEL, "non-vacuity: the header's guess must differ from the local model"
    uri = f"file:///z0o2p19/{dst}/legacy.md"
    texts = ["z0o2p19 legacy one", "z0o2p19 legacy two"]
    records = [{
        "id": _chash(t), "document": t, "metadata": {"chunk_text_hash": _chash(t)},
        "embedding": _vec(600 + i).tobytes(),
        "owner": {"source_uri": uri, "title": "legacy.md", "content_type": "knowledge", "position": i},
    } for i, t in enumerate(texts)]
    f = tmp_path / "legacy.nxexp"
    _write_nxexp(f, dst, records, model=guess)

    result = import_collection(db=client, input_path=f, target_collection=dst)

    assert (result["imported_count"], result["owned_count"]) == (2, 2), result
    assert reader.by_source_uri(uri).index_state == "complete"
    assert {r["id"]: r["embedding"] for r in records} == _stored_vectors(client, tmp_path, dst)


def test_a_cce_collection_is_paged_at_the_write_cap_not_at_the_embed_cap(
    t2_service_env, tmp_path, monkeypatch,
):
    """The 64-row cap on a CCE collection bounds the ENGINE'S EMBEDDING latency; an import embeds
    nothing, so it pages at the record-write cap."""
    client = HttpVectorClient(tenant=t2_service_env)
    dst = _coll("pagecap")
    records, _ = _shaped_file(dst, docs=4)
    f = tmp_path / "pagecap.nxexp"
    _write_nxexp(f, dst, records)
    monkeypatch.setattr(hvc, "per_collection_chunk_cap", lambda *a, **kw: 2)
    pages: list[int] = []
    real = exporter_mod._OwnerImport.flush
    monkeypatch.setattr(exporter_mod._OwnerImport, "flush",
                        lambda self, page: (pages.append(len(page)), real(self, page))[1])

    import_collection(db=client, input_path=f, target_collection=dst)

    assert pages and max(pages) == len(records), pages


def test_the_snapshot_minus_written_sweep_list_runs_through_trailing_sweeps_against_the_real_engine(
    t2_service_env, monkeypatch,
):
    """A fresh document whose pre-run manifest has 650 chunks is rewritten as two rows (one of them an
    old chunk). The deferred sweep is the begin snapshot minus what the run wrote, 649 chashes: 300
    ride the last data append, two sweep-only appends carry the rest, and the stamp rides the last.
    Every other piece is pinned by a fake or by a Java test; this drives the composition end to end."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    cat = make_catalog_writer()
    owner = cat.register_owner("knowledge", "curator")
    dst = _coll("trailsweep")
    uri = f"file:///z0o2p19/{dst}/big.py"
    register_seed_collections(dst)
    doc = str(cat.register(owner=owner, title="big.py", content_type="code",
                           physical_collection=dst, source_uri=uri))
    rng = np.random.default_rng(650)

    def chunk(text: str) -> dict:
        return {"chash": _chash(text), "text": text, "metadata": {},
                "embedding": rng.standard_normal(_DIM).astype(np.float32).tolist()}

    old = [chunk(f"z0o2p19 old chunk {i}") for i in range(650)]
    rows = [{"chash": c["chash"], "position": i} for i, c in enumerate(old)]
    cat.write_manifest_many([(doc, rows[:300])], collection=dst, chunks=old[:300], embedding_model=_MODEL)
    cat.append_manifest_many([(doc, rows[300:600])], collection=dst, chunks=old[300:600], embedding_model=_MODEL)
    cat.append_manifest_many([(doc, rows[600:])], collection=dst, chunks=old[600:], embedding_model=_MODEL)
    assert len(_manifest(reader, doc)) == 650

    appends: list[dict] = []
    real_append = hcc.HttpCatalogClient.append_manifest_many

    def _spy(self, docs, *a, **kw):
        out = real_append(self, docs, *a, **kw)
        appends.append({"sweep": (kw.get("sweep_chashes") or {}).get(doc), "complete": kw.get("complete"),
                        "swept": out.get("swept"), "skipped": out.get("sweep_skipped")})
        return out

    monkeypatch.setattr(hcc.HttpCatalogClient, "append_manifest_many", _spy)
    new = chunk("z0o2p19 the one new chunk")
    w = MultiDocumentImportWriter(
        cat, collection=dst, content_hash=_chash("the file"), embedding_model=_MODEL,
        force_re_embed=True, metadata_merge=True)
    w.register_document(doc, total_rows=2, max_position=1)
    w.write_page({doc: [{"chash": new["chash"], "position": w.claim_position(doc, 0)}]},
                 {new["chash"]: new})
    res = w.write_page({doc: [{"chash": old[0]["chash"], "position": w.claim_position(doc, 1)}]},
                       {old[0]["chash"]: old[0]})

    assert res.finished == [doc]
    assert [len(a["sweep"] or []) for a in appends] == [300, 300, 49], appends
    assert [a["complete"] is not None for a in appends] == [False, False, True]
    assert sum(int(a["swept"] or 0) for a in appends) == 649 and not any(a["skipped"] for a in appends)
    assert w.sweep_skipped == 0
    survivors = {c["chash"] for c in old} | {new["chash"]}
    stored = set()
    ids = sorted(survivors)
    for i in range(0, len(ids), 300):
        stored |= client.existing_ids(dst, ids[i:i + 300])
    assert stored == {old[0]["chash"], new["chash"]}, "every swept chunk is gone and the two live ones stay"
    assert [c for _, c in _manifest(reader, doc)] == [new["chash"], old[0]["chash"]]
    assert reader.resolve(doc).index_state == "complete"


# ── a run that ends before anything landed removes the documents the prepass registered (nexus-z0o2p.35, M4) ──


def _record_minted(monkeypatch) -> list[str]:
    """Tumblers the prepass registered (the engine's ``created`` answer), for a non-vacuity count."""
    minted: list[str] = []
    real = exporter_mod._resolve_owner_document

    def _spy(group, *a, **kw):
        own = kw["minted_out"]                  # the importer's own list: it must keep what is registered
        before = len(own)
        out = real(group, *a, **kw)
        minted.extend(own[before:])
        return out

    monkeypatch.setattr(exporter_mod, "_resolve_owner_document", _spy)
    return minted


def _documents_present(reader, expected) -> list[str]:
    return [u for u in expected if reader.by_source_uri(u) is not None]


@pytest.mark.parametrize("code", [400, 422, 409])
def test_a_first_request_the_engine_refuses_removes_the_documents_the_prepass_registered(
    t2_service_env, tmp_path, small_pages, monkeypatch, code,
):
    """Old engine, a 4xx: nothing landed and nothing can, so every document the prepass registered is a
    phantom (zero chunks, never fenced) and the import removes it rather than leave the debris the note
    and PDF writers already clean up."""
    import httpx

    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll(f"refused-first-{code}")
    records, expected = _shaped_file(dst, docs=4)
    f = tmp_path / "refused-first.nxexp"
    _write_nxexp(f, dst, records)
    minted = _record_minted(monkeypatch)
    real_post = hcc.HttpCatalogClient._post

    def _refuse(self, path, body=None, **kw):
        if path in _DATA_PATHS:
            req = httpx.Request("POST", "http://engine.invalid" + path)
            raise httpx.HTTPStatusError(
                f"HTTP {code}", request=req, response=httpx.Response(code, request=req))
        return real_post(self, path, body, **kw)

    monkeypatch.setattr(hcc.HttpCatalogClient, "_post", _refuse)
    with pytest.raises(httpx.HTTPStatusError):
        import_collection(db=client, input_path=f, target_collection=dst)

    assert len(minted) == len(expected), "non-vacuity: the prepass registered every document"
    assert _documents_present(reader, expected) == [], "a phantom registration survived the refusal"


def test_a_failure_before_the_first_page_removes_the_documents_the_prepass_registered(
    t2_service_env, tmp_path, small_pages, monkeypatch,
):
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("died-before-page-1")
    records, expected = _shaped_file(dst, docs=4)
    f = tmp_path / "died-before.nxexp"
    _write_nxexp(f, dst, records)
    minted = _record_minted(monkeypatch)
    _die_at_page(monkeypatch, 0)
    with pytest.raises(_ClientDied):
        import_collection(db=client, input_path=f, target_collection=dst)
    assert len(minted) == len(expected), "non-vacuity: the prepass registered every document"
    assert _documents_present(reader, expected) == []


def test_a_request_that_may_have_committed_keeps_the_documents(
    t2_service_env, tmp_path, small_pages, monkeypatch,
):
    """Control: the same run, but the first request dies in flight (outcome unknown). It may have
    committed, so nothing is removed and a rerun resumes the documents."""
    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = _coll("died-in-flight")
    records, expected = _shaped_file(dst, docs=4)
    f = tmp_path / "in-flight.nxexp"
    _write_nxexp(f, dst, records)
    minted = _record_minted(monkeypatch)
    with monkeypatch.context() as m:
        _die_at_data_request(m, 0)
        with pytest.raises(_ClientDied):
            import_collection(db=client, input_path=f, target_collection=dst)
    assert len(minted) == len(expected)
    assert sorted(_documents_present(reader, expected)) == sorted(expected)
    rerun = import_collection(db=client, input_path=f, target_collection=dst)
    assert rerun["unowned_count"] == 0
    for uri in expected:
        assert reader.by_source_uri(uri).index_state == "complete"


def test_a_document_that_already_existed_is_never_removed(
    t2_service_env, tmp_path, small_pages, monkeypatch,
):
    """Only a document THIS run registered is a phantom. One found by source_uri is not, even when
    it holds no chunk yet."""
    import httpx

    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    writer = make_catalog_writer()
    dst = _coll("existing-kept")
    records, expected = _shaped_file(dst, docs=3)
    f = tmp_path / "existing.nxexp"
    _write_nxexp(f, dst, records)
    owner = exporter_mod._resolve_import_owner_tumbler(dst, reader, writer)
    for uri in expected:                        # registered beforehand, so the import only FINDS them
        register_seed_collections(dst)
        writer.register(owner=owner, title=uri, content_type="code", physical_collection=dst, source_uri=uri)
    assert sorted(_documents_present(reader, expected)) == sorted(expected)
    minted = _record_minted(monkeypatch)
    real_post = hcc.HttpCatalogClient._post

    def _refuse(self, path, body=None, **kw):
        if path in _DATA_PATHS:
            req = httpx.Request("POST", "http://engine.invalid" + path)
            raise httpx.HTTPStatusError("HTTP 422", request=req, response=httpx.Response(422, request=req))
        return real_post(self, path, body, **kw)

    monkeypatch.setattr(hcc.HttpCatalogClient, "_post", _refuse)
    with pytest.raises(httpx.HTTPStatusError):
        import_collection(db=client, input_path=f, target_collection=dst)
    assert minted == [], "non-vacuity: this run registered nothing"
    assert sorted(_documents_present(reader, expected)) == sorted(expected)


# ── nexus-8hhbk: an imported document is stamped with its own content hash ──


def _pdf_bundle(path: Path, collection: str, docs: list[tuple[str, str | None]]) -> None:
    """One record per document: ``(source name, the source file's content_hash or None)``."""
    rng = np.random.default_rng(88)
    records = []
    for name, content_hash in docs:
        text = f"8hhbk {name} body"
        meta = {"chunk_text_hash": _chash(text), "source_path": f"/8hhbk/{name}.pdf"}
        if content_hash is not None:
            meta["content_hash"] = content_hash
        records.append({
            "id": _chash(text), "document": text, "metadata": meta,
            "embedding": rng.standard_normal(_DIM).astype(np.float32).tobytes(),
            "owner": {"source_uri": f"file:///8hhbk/{collection}/{name}.pdf", "title": name,
                      "content_type": "pdf", "position": 0},
        })
    _write_nxexp(path, collection, records)


def test_the_completion_hash_is_unique_to_the_file_and_the_document() -> None:
    h = _document_completion_hash("F" * 64, "1.1.1")
    assert len(h) == 64 and h != "F" * 64
    assert _document_completion_hash("F" * 64, "1.1.1") == h            # a re-import stamps the same
    assert _document_completion_hash("F" * 64, "1.1.2") != h
    assert _document_completion_hash("E" * 64, "1.1.1") != h


def test_an_imported_bundles_pdfs_get_keys_of_their_own_and_are_not_joined_as_same_as(
    t2_service_env, tmp_path,
) -> None:
    """The bundle's sha256 was stamped as every document's index_content_hash, so after nexus-utkop
    (same-as keyed on it) every pdf of one bundle would join. Three PDFs, two of them carrying the
    SAME chunk content_hash (which the import must not trust as a document key), come out with three
    different keys, none the bundle's and none a chunk's, and the linker joins none."""
    from nexus.catalog.link_generator import generate_pdf_corpus_links  # noqa: PLC0415 — this test only

    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    dst = "docs__z0o2p19-8hhbk__bge-base-en-v15-768__v1"
    f = tmp_path / "pdfs.nxexp"
    ha = _chash("8hhbk file a")
    _pdf_bundle(f, dst, [("a", ha), ("b", ha), ("c", None)])

    result = import_collection(db=client, input_path=f, target_collection=dst)
    assert result["imported_count"] == 3, result

    entries = {n: reader.by_source_uri(f"file:///8hhbk/{dst}/{n}.pdf") for n in "abc"}
    assert all(e is not None and e.index_state == "complete" for e in entries.values()), entries
    keys = {n: e.index_content_hash for n, e in entries.items()}
    assert len(set(keys.values())) == 3, keys
    assert not set(keys.values()) & {ha, _file_sha256(f)}, keys
    tumblers = {str(e.tumbler) for e in entries.values()}
    writer = make_catalog_writer()
    try:
        generate_pdf_corpus_links(reader, writer=writer)
    finally:
        writer.close()
    joined = [
        lnk for t in tumblers for lnk in reader.link_query(from_t=t, link_type="same-as")
        if str(lnk.to_tumbler) in tumblers
    ]
    assert joined == [], joined


# ── nexus-mjikf: a whole imported document keeps its source's own content key ──


_KA = "ab" * 32


def test_the_source_key_is_used_only_for_a_whole_document_of_one_group() -> None:
    unique = _document_completion_hash("F" * 64, "1.1.1")
    whole = [(_KA, 3)]
    assert _document_completion_hash("F" * 64, "1.1.1", whole, 3) == _KA
    assert _document_completion_hash("F" * 64, "1.1.1", [("not-a-digest", 3)], 3) == unique
    assert _document_completion_hash("F" * 64, "1.1.1", [(_KA.upper(), 3)], 3) == unique
    assert _document_completion_hash("F" * 64, "1.1.1", [(12345, 3)], 3) == unique  # type: ignore[list-item]
    assert _document_completion_hash("F" * 64, "1.1.1", whole, 2) == unique          # a row short
    assert _document_completion_hash("F" * 64, "1.1.1", [None], 3) == unique         # poisoned group
    assert _document_completion_hash("F" * 64, "1.1.1", [("", 3)], 3) == unique      # source not complete
    assert _document_completion_hash("F" * 64, "1.1.1", [(_KA, None)], 3) == unique      # an old bundle
    assert _document_completion_hash("F" * 64, "1.1.1", whole + whole, 6) == unique  # two groups
    assert _document_completion_hash("F" * 64, "1.1.1", [(_KA, True)], 1) == unique


def test_a_group_whose_records_disagree_on_the_source_pair_is_poisoned() -> None:
    groups: dict[str, dict] = {}
    o = {"source_uri": "file:///x.pdf", "title": "x", "content_type": "pdf"}
    _locate_owner_group(groups, {**o, "position": 0, "index_content_hash": _KA, "manifest_rows": 2},
                        fallback_source_uri="", fallback_title="", fallback_content_type="pdf",
                        target_collection="docs__t__bge-base-en-v15-768__v1")
    assert groups["file:///x.pdf"]["source"] == (_KA, 2)
    _locate_owner_group(groups, {**o, "position": 1, "index_content_hash": _KA, "manifest_rows": 3},
                        fallback_source_uri="", fallback_title="", fallback_content_type="pdf",
                        target_collection="docs__t__bge-base-en-v15-768__v1")
    assert groups["file:///x.pdf"]["source"] is None
    _locate_owner_group(groups, {**o, "position": 2, "index_content_hash": _KA, "manifest_rows": 2},
                        fallback_source_uri="", fallback_title="", fallback_content_type="pdf",
                        target_collection="docs__t__bge-base-en-v15-768__v1")
    assert groups["file:///x.pdf"]["source"] is None, "a poisoned group never recovers"
    old_bundle: dict[str, dict] = {}
    _locate_owner_group(old_bundle, {**o, "position": 0}, fallback_source_uri="", fallback_title="",
                        fallback_content_type="pdf", target_collection="docs__t__bge-base-en-v15-768__v1")
    assert old_bundle["file:///x.pdf"]["source"] == ("", None)


def _group_of(pairs_and_hashes: list[tuple[int, str | None]], key: str = _KA, rows: int = 2) -> dict:
    """One owner group built record by record the way the prepass builds it."""
    groups: dict[str, dict] = {}
    o = {"source_uri": "file:///w.pdf", "title": "w", "content_type": "pdf",
         "index_content_hash": key, "manifest_rows": rows}
    for position, content_hash in pairs_and_hashes:
        group, pos = _locate_owner_group(
            groups, {**o, "position": position}, fallback_source_uri="", fallback_title="",
            fallback_content_type="pdf", target_collection="docs__t__bge-base-en-v15-768__v1")
        meta = {} if content_hash is None else {"content_hash": content_hash}
        _note_source_evidence(group, meta, pos)
    return groups["file:///w.pdf"]


def test_a_source_key_counts_only_when_a_chunk_witnesses_it_and_every_position_is_held_once() -> None:
    assert _whole_source(_group_of([(0, _KA), (1, _KA)])) == (_KA, 2)
    assert _whole_source(_group_of([(0, _KA), (1, None)])) == (_KA, 2)           # one witness is enough
    # A release before nexus-8hhbk stamped the bundle sha256 on every document: no chunk carries it.
    assert _whole_source(_group_of([(0, "ee" * 32), (1, "ee" * 32)])) is None
    assert _whole_source(_group_of([(0, None), (1, None)])) is None
    assert _whole_source(_group_of([(0, _KA), (0, _KA)])) is None                # a record read twice
    assert _whole_source(_group_of([(0, _KA), (2, _KA)])) is None                # a position missing
    assert _whole_source(_group_of([(0, _KA)])) is None                          # a row short
    huge = _group_of([(0, _KA)], rows=10**12)                                      # never built as a range
    assert _whole_source(huge) is None
    unusable = _group_of([(0, None), (1, None)], key="")                           # an incomplete source
    assert "positions" not in unusable


class _StubOwnerReader:
    """The three batched reads _resolve_export_owners makes, over two documents sharing chunk c2."""

    def __init__(self, state_a: str | None) -> None:
        self._state_a = state_a

    def docs_for_chashes(self, chashes):
        return {"c1": ["1.1.1"], "c2": ["1.1.1", "1.1.2"], "c3": ["1.1.2"]}

    def get_manifests(self, tumblers):
        row = lambda c, p: type("Row", (), {"chash": c, "position": p})()  # noqa: E731
        return {"1.1.1": [row("c1", 0), row("c2", 1)], "1.1.2": [row("c3", 0), row("c2", 1), row("c2", 2)]}

    def resolve_many(self, tumblers):
        mk = lambda t, k, st: type("E", (), {  # noqa: E731
            "physical_collection": "docs__s", "source_uri": f"file:///{t}", "title": t,
            "content_type": "pdf", "index_content_hash": k, "index_state": st,
            "meta": {"content_hash": k} if t == "1.1.1" else {}})()
        return {"1.1.1": mk("1.1.1", _KA, self._state_a), "1.1.2": mk("1.1.2", "cd" * 32, "complete")}


@pytest.mark.parametrize("state_a,key_a", [("complete", _KA), ("indexing", ""), ("failed", ""), (None, "")])
def test_export_writes_the_owners_key_only_when_complete_and_its_manifest_rows(state_a, key_a) -> None:
    owners = _resolve_export_owners(_StubOwnerReader(state_a), ["c1", "c2", "c3"], "docs__s")
    assert owners["c1"]["index_content_hash"] == key_a and owners["c1"]["manifest_rows"] == 2
    assert owners["c2"]["source_uri"] == "file:///1.1.1"          # the lower tumbler owns the shared chunk
    assert owners["c3"]["index_content_hash"] == "cd" * 32 and owners["c3"]["manifest_rows"] == 3
    # nexus-3ajpd: the catalog's own record that the key is a file hash: the registration holds
    # the same value (1.1.1 does; 1.1.2 registered without one) and the document is complete.
    assert owners["c1"]["key_registered"] is (state_a == "complete")
    assert owners["c3"]["key_registered"] is False


class _ReindexingReader(_StubOwnerReader):
    """A reader whose document 1.1.1 is re-indexed between its two entry reads (nexus-6pfgb.1).

    The log names the order of the reads. ``resolve_many`` answers from ``entry_reads``: the first
    call returns the first state, every later call the second. The manifests are always the OLD
    ones, as they are when the re-index lands after the manifest read."""

    def __init__(self, first: tuple[str, ...], then: tuple[str, ...]) -> None:
        # (run id, key) or (run id, key, index_state); the state defaults to "complete"
        super().__init__("complete")
        self.log: list[str] = []
        self._states = [first, then]
        self._resolves = 0

    def docs_for_chashes(self, chashes):
        self.log.append("docs_for_chashes")
        return super().docs_for_chashes(chashes)

    def get_manifests(self, tumblers):
        self.log.append("get_manifests")
        return super().get_manifests(tumblers)

    def resolve_many(self, tumblers):
        self.log.append("resolve_many")
        run_id, key, *state = self._states[min(self._resolves, 1)]
        self._resolves += 1
        out = super().resolve_many(tumblers)
        e = out["1.1.1"]
        e.index_content_hash, e.index_run_id, e.meta = key, run_id, {"content_hash": key}
        e.index_state = state[0] if state else "complete"
        out["1.1.2"].index_run_id = "run-b"
        return out


_KB = "ef" * 32


@pytest.mark.parametrize(
    "first,then",
    [
        pytest.param(("run-1", _KA), ("run-2", _KB), id="re-index-to-a-new-key"),
        pytest.param(("run-1", _KA), ("run-2", _KA), id="two-re-indexes-back-to-the-same-key"),
        # A run that began before the first read and finished before the second: beginIndexRun wrote the
        # run id and the key at the start, so both fences are equal and only the state moved.
        pytest.param(("run-1", _KA, "indexing"), ("run-1", _KA, "complete"), id="run-in-flight-at-the-first-read-completes"),
    ],
)
def test_a_reindex_between_the_entry_reads_drops_the_key_and_its_registration_witness(first, then) -> None:
    """nexus-6pfgb.1: the entry is read before the manifests and again after them. When the document's
    fence (run id, key) differs between the two reads, the manifest rows and chunks read in between may
    belong to neither, so the record carries no key and no registration witness (the importer then
    cannot stamp the old rows with the new key). A document that did not move keeps both."""
    reader = _ReindexingReader(first, then)
    owners = _resolve_export_owners(reader, ["c1", "c2", "c3"], "docs__s")
    assert owners["c1"]["index_content_hash"] == "" and owners["c1"]["key_registered"] is False
    assert owners["c1"]["manifest_rows"] == 2, "the rows read are reported as read"
    assert owners["c3"]["index_content_hash"] == "cd" * 32, "a document that did not move keeps its key"
    # The first entry read comes before the manifests: that order is what the comparison rests on.
    assert reader.log == ["docs_for_chashes", "resolve_many", "get_manifests", "resolve_many"], reader.log


def test_a_quiescent_source_keeps_the_key_and_its_registration_witness() -> None:
    reader = _ReindexingReader(("run-1", _KA), ("run-1", _KA))
    owners = _resolve_export_owners(reader, ["c1", "c2", "c3"], "docs__s")
    assert owners["c1"]["index_content_hash"] == _KA and owners["c1"]["key_registered"] is True


def _native_pdf(cat, owner, coll: str, name: str, key: str, texts: list[str]) -> str:
    """A natively indexed, complete pdf document owning *texts* at positions 0..n-1."""
    uri = f"file:///mjikf/{coll}/{name}.pdf"
    register_seed_collections(coll)
    doc = str(cat.register(owner=owner, title=name, content_type="pdf", physical_collection=coll,
                           source_uri=uri))
    chashes = [_chash(t) for t in texts]
    cat.write_manifest_many(
        [(doc, [{"chash": c, "position": i} for i, c in enumerate(chashes)])], collection=coll,
        chunks=[{"chash": c, "text": t, "metadata": {}, "embedding": _vec(700 + i).tolist()}
                for i, (c, t) in enumerate(zip(chashes, texts))],
        embedding_model=_MODEL)
    # The legacy per-chunk content_hash a pre-RDR-236 indexer wrote is seeded by SQL (a repeat seed merges
    # metadata): the engine refuses a key outside the CHUNK set on the route from Phase 4 Step 2c on, and this
    # test is about an import meeting such rows.
    seed_chunks_direct(coll, chashes, texts, [{"content_hash": key} for _ in texts],
                       embeddings=[_vec(700 + i).tolist() for i in range(len(texts))])
    cat.begin_index_run(doc, key, "native-run", coll)
    cat.complete_index_run(doc, key, len(chashes))
    return doc


def test_a_whole_imported_pdf_keeps_its_native_key_and_joins_a_native_copy_a_truncated_one_does_not(
    t2_service_env, tmp_path,
) -> None:
    from nexus.catalog.link_generator import generate_pdf_corpus_links  # noqa: PLC0415 — this test only

    client = HttpVectorClient(tenant=t2_service_env)
    reader = make_catalog_reader()
    cat = make_catalog_writer()
    try:
        owner = cat.register_owner("knowledge", "curator")
        src = "docs__mjikf-src__bge-base-en-v15-768__v1"
        dst = "docs__mjikf-dst__bge-base-en-v15-768__v1"
        ka, kb = _chash("mjikf bytes of a"), _chash("mjikf bytes of b")
        shared = "mjikf a boilerplate page"
        a = _native_pdf(cat, owner, src, "a", ka, ["mjikf a page 1", shared, "mjikf a page 3"])
        b = _native_pdf(cat, owner, src, "b", kb, ["mjikf b page 1", shared])
        assert Tumbler.parse(a).segments < Tumbler.parse(b).segments    # a owns the shared chunk on export
        native_copy = _native_pdf(cat, owner, dst, "a-native", ka, ["mjikf a page 1", shared, "mjikf a page 3"])

        f = tmp_path / "src.nxexp"
        export_collection(db=client, collection_name=src, output_path=f)
        result = import_collection(db=client, input_path=f, target_collection=dst)
        assert result["imported_count"] >= 4, result

        # source_uri is tenant-unique, so the import resolves to the source documents themselves only
        # when they live in the target; here they live in src, so the import COPIED them.
        copies = [e for e in reader.all_documents(content_type="pdf") if e.physical_collection == dst]
        by_title = {e.title: e for e in copies}
        assert by_title["a"].index_content_hash == ka, by_title["a"]
        assert by_title["b"].index_content_hash not in (kb, ka), by_title["b"]   # truncated: unique key

        # nexus-3ajpd invariant: an import never writes a fence or derived key into a chunk's
        # ``content_hash``. Since nexus-6pfgb.18 it writes no ``content_hash`` at all: the key is a
        # document key, held by the catalog entry the import registers, and the exported record's value
        # (the last writer's) stays out of the target row. The exporter's chunk-row witness
        # (:func:`_note_source_evidence`) reads the EXPORT record, not the stored row, so the document
        # still gets the unique key (never a wrong one).
        exported = {r["id"]: r["metadata"].get("content_hash") for r in _read_nxexp(f)}
        assert len(exported) >= 4 and all(v in (ka, kb) for v in exported.values()), exported   # non-vacuous
        stored = client.get_collection(dst).get(ids=list(exported), include=["metadatas"], sensitivity="include")
        stored_hash = {i: m.get("content_hash") for i, m in zip(stored["ids"], stored["metadatas"])}
        assert len(stored_hash) == len(exported), "the imported chunks were not examined"
        # a's chunks sit on rows the native copy ("a-native") already wrote with ka; b's key lands nowhere
        assert set(stored_hash.values()) <= {None, ka}, stored_hash
        derived = {e.index_content_hash for e in copies}
        # exactly one key beyond a's: b's own unique one (a copy that got a third key, or b stamped
        # with a's, would fail this; ``b in derived`` could not, derived being built from the copies)
        assert derived - {ka} == {by_title["b"].index_content_hash}, derived
        assert not (derived - {ka}) & set(stored_hash.values()), "a derived key landed on a chunk"
        assert kb not in stored_hash.values(), "the import restamped a document key onto a chunk row"

        writer = make_catalog_writer()
        try:
            generate_pdf_corpus_links(reader, writer=writer)
        finally:
            writer.close()
        # same-as links every member of a key group to its lowest tumbler (the source a here), so the
        # imported copy and the native copy are joined through that anchor: one component.
        imported_a = str(by_title["a"].tumbler)
        anchor_of = {
            t: {str(lnk.to_tumbler) for lnk in reader.link_query(from_t=t, link_type="same-as")}
            for t in (imported_a, native_copy)
        }
        assert anchor_of[imported_a] and anchor_of[imported_a] == anchor_of[native_copy] == {a}, anchor_of
        b_links = reader.link_query(from_t=str(by_title["b"].tumbler), link_type="same-as")
        assert b_links == [], b_links
    finally:
        cat.close()
