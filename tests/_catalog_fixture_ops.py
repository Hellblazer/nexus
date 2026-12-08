# SPDX-License-Identifier: AGPL-3.0-or-later
"""Substrate-agnostic catalog fixture access for the unit suite (nexus-aqbrk).

RDR-158/155 substrate port. A large family of catalog tests seeds state with
``Catalog.init(dir)`` and then drives a CLI verb or hook that reads the
catalog through ``make_catalog_reader`` / ``make_catalog_writer``. Under the
engine substrate those two disagree: the test writes the LOCAL ``.catalog.db``
while the code under test reads the SERVICE catalog, so every count comes back
zero and every field empty — the bucket-2 "opaque assert" profile
(``assert 0 == 2024``, ``assert '' == 'Vaswani et al.'``).

:class:`ActiveCatalog` closes that gap by routing the test's own seeding
through the SAME factories the code under test uses. The test then exercises
whichever catalog is real, which is strictly more coverage than the local-only
form it replaces.

HISTORY. The local-only verb family this module used to carve out (``nx
catalog synthesize-log``, the doctor replay/consistency verbs, their
``local_catalog_backend`` pin) died with the local SQLite catalog in the
nexus-i711w terminal deletion; the fixture was removed in the Stage 5
sweep. Everything routes through the factories now.
"""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

import pytest

from nexus.catalog.catalog_protocol import CATALOG_WRITE_OPS

__all__ = [
    "ActiveCatalog",
    "active_reader",
    "bypass_fk_seed_chunk",
    "catalog_hook_seeded",
    "catalog_markdown_hook_seeded",
    "catalog_pdf_hook_seeded",
    "catalog_store_hook_seeded",
    "catalog_store_hook_tracked_seeded",
    "count_documents",
    "documents_by_file_path",
    "documents_by_title",
    "fk_dropped_for_dangling_seed",
    "give_chunks_a_live_owner",
    "only_document",
    "register_real_doc_id",
    "register_seed_collections",
    "registered_or_seeded",
    "restore_fk_after_dangling_seeds",
    "seed_row_when_profile_refuses",
    "seed_manifest_chunks",
    "seed_note_manifest",
    "unroutable_write_target",
]


def register_seed_collections(*names: str) -> None:
    """Register each collection in *names* before a seed registers a document under it.

    RDR-229 P3.1 (nexus-p2m1x.17): the engine answers ``/v1/catalog/doc/register`` for a collection with no
    registry row with a typed 422 (``unregistered_collection``), so a seed that names a collection in
    ``physical_collection`` registers the collection first, the way every production writer does:
    through :func:`nexus.corpus.ensure_collection_registered`, the client's own registration call (cached per
    process, derived from the name, profile-checked). An empty name is skipped, and so is a collection that
    already has a registry row: a test that registered it with fields of its own keeps them (the engine refuses
    a second registration under a different model, and re-deriving the fields from the name could differ).

    A name that carries a model the substrate's engine will not register (a ``voyage-context-3`` name on the
    bge-profile substrate: a test of the external-embedder rules needs a collection registered under that model)
    is refused by the registration. It then gets the registry row a superuser would write, with the model its name
    carries (a name that carries none: the substrate's bge-768 profile), so the seed still names a registered
    collection.
    """
    from nexus.catalog.http_catalog_client import HttpCatalogClient
    from nexus.corpus import ensure_collection_registered

    wanted = list(dict.fromkeys(n for n in names if n))
    if not wanted:
        return
    with HttpCatalogClient() as cat:
        absent = [name for name in wanted if cat.get_collection(name) is None]
    for name in absent:
        try:
            ensure_collection_registered(name)
        except Exception as exc:  # noqa: BLE001 — narrowed below: only the profile refusal seeds the row
            if not is_profile_refusal(exc):
                raise
            _register_collection_row(name)


@pytest.fixture(autouse=True)
def seed_row_when_profile_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """The doc_indexer pre-flight's collection registration, on a substrate whose engine profile refuses the model
    the collection's name carries.

    RDR-229 P3.1 (nexus-p2m1x.17): the pre-flight registers the document's collection first
    (``nexus.doc_indexer.ensure_collection_registered``). A test that indexes into a collection named for a model
    other than the substrate's bge profile (a ``voyage-context-3`` or ``minilm-l6-v2-384`` name, derived from its
    ``corpus``) meets the engine's refusal of that registration. This fixture gives that collection the registry
    row a superuser writes, with the model its name carries, so the document registers under it as it does where the
    profile and the name agree. Every other outcome of the registration is the real one.

    Autouse, so a module opts in by importing it by name (``from tests._catalog_fixture_ops import
    seed_row_when_profile_refuses  # noqa: F401``); a module that does not import it is unaffected.
    """
    import nexus.doc_indexer as doc_indexer
    import nexus.registration_retry as registration_retry

    monkeypatch.setattr(doc_indexer, "ensure_collection_registered", registered_or_seeded(doc_indexer.ensure_collection_registered))
    # The pre-flight registers through the one seam every registration before a document shares.
    monkeypatch.setattr(
        registration_retry, "register_collection_for_write",
        registered_or_seeded(registration_retry.register_collection_for_write))


def registered_or_seeded(real: Any) -> Any:
    """*real* (``ensure_collection_registered``) with a registry row seeded for a name whose registration fails.

    For a test that must run a registration against a substrate whose engine profile refuses the model the
    collection's name carries: every other outcome of the registration is the real one."""

    def wrapper(name: str, *args: Any, **kwargs: Any) -> Any:
        try:
            return real(name, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — narrowed below: only the profile refusal seeds the row
            if not is_profile_refusal(exc):
                raise
            _register_collection_row(name)
            return None

    return wrapper


#: The engine's typed reason for a registration its embedding profile refuses (``CollectionRegistration.
#: EMBEDDING_PROFILE_MISMATCH_REASON``, RDR-229 P3.1), and its message text, matched only on an engine that sends no
#: reason yet.
_PROFILE_REFUSAL_REASON = "embedding_profile_mismatch"
_PROFILE_REFUSAL_MARKER = "refusing to register"


def is_profile_refusal(exc: BaseException) -> bool:
    """True only for the embedding-profile refusal of a registration: the client's own check
    (:class:`nexus.corpus.EmbeddingProfileMismatchError`) or the engine's 422 carrying its refusal text.

    RDR-229 P3.1 (nexus-p2m1x.17, linda 2026-11-22): the raw-row fallback in :func:`register_seed_collections` and
    :func:`registered_or_seeded` exists ONLY for fixtures named for an off-profile model (a ``voyage-context-3`` or
    ``minilm-l6-v2-384`` name on the bge-profile substrate). Any other failure of a registration (an unreachable
    registry, a bad name, a server error) is a real one and raises, so a registration bug cannot hide behind the
    fallback. Removing the fallback entirely means renaming the voyage fixtures; that is noted on nexus-p2m1x.17.
    """
    import httpx  # noqa: PLC0415 — deferred, as this module's other imports are

    from nexus.corpus import EmbeddingProfileMismatchError  # noqa: PLC0415 — deferred: nexus.corpus is heavy

    if isinstance(exc, EmbeddingProfileMismatchError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        if response is None or response.status_code != 422:
            return False
        try:
            reason = response.json().get("reason")
        except Exception:  # noqa: BLE001 — a body that is not JSON carries no reason
            reason = None
        if reason is not None:
            return reason == _PROFILE_REFUSAL_REASON
        return _PROFILE_REFUSAL_MARKER in str(exc)  # an engine without the typed reason
    return False


def catalog_markdown_hook_seeded(*args: Any, **kwargs: Any) -> Any:
    """``nexus.doc_indexer._catalog_markdown_hook`` with its collection registered first (RDR-229 P3.1, as
    :func:`catalog_pdf_hook_seeded`): the markdown run's hook fires after the run's own registration."""
    from nexus.doc_indexer import _catalog_markdown_hook

    register_seed_collections(kwargs["collection_name"] if "collection_name" in kwargs else args[1])
    return _catalog_markdown_hook(*args, **kwargs)


def catalog_pdf_hook_seeded(*args: Any, **kwargs: Any) -> Any:
    """``nexus.pipeline_stages._catalog_pdf_hook`` with its collection registered first (RDR-229 P3.1, as
    :func:`catalog_hook_seeded`): the PDF run's hook fires after the run's own registration of the collection."""
    from nexus.pipeline_stages import _catalog_pdf_hook

    register_seed_collections(kwargs["collection_name"] if "collection_name" in kwargs else args[1])
    return _catalog_pdf_hook(*args, **kwargs)


def catalog_store_hook_tracked_seeded(*args: Any, **kwargs: Any) -> Any:
    """``nexus.catalog.store_hook.catalog_store_hook_tracked`` with its collection registered first (RDR-229 P3.1):
    ``put_note`` registers the collection before it calls the hook, so a test calling the hook does the same."""
    from nexus.catalog.store_hook import catalog_store_hook_tracked

    register_seed_collections(kwargs["collection_name"] if "collection_name" in kwargs else args[2])
    return catalog_store_hook_tracked(*args, **kwargs)


def catalog_store_hook_seeded(*args: Any, **kwargs: Any) -> Any:
    """:func:`catalog_store_hook_tracked_seeded`'s back-compat form: the tumbler only."""
    tumbler, _created = catalog_store_hook_tracked_seeded(*args, **kwargs)
    return tumbler


def catalog_hook_seeded(*args: Any, **kwargs: Any) -> dict:
    """``nexus.indexer._catalog_hook`` with the collections of its ``indexed_files`` registered first.

    RDR-229 P3.1 (nexus-p2m1x.17): the engine refuses a document under an unregistered collection, and
    ``_run_index`` registers every collection it indexes into before it calls the hook, so a test that calls the
    hook directly does what the run does: registers them first. ``indexed_files`` is the hook's fifth parameter,
    ``(path, content_type, collection)`` rows.
    """
    from nexus.indexer import _catalog_hook

    indexed = kwargs["indexed_files"] if "indexed_files" in kwargs else (args[4] if len(args) > 4 else [])
    register_seed_collections(*{row[2] for row in indexed})
    return _catalog_hook(*args, **kwargs)


def _register_collection_row(name: str) -> None:
    """The registry row for *name* as a superuser writes it, with the embedding model the name carries."""
    from nexus.catalog.rows.legacy_names import embedding_model_for_collection_name
    from nexus.corpus import collection_registration_kwargs
    from tests._chunk_seed import _lit, ambient_tenant

    fields = collection_registration_kwargs(name)
    # The model the name carries; a name that carries none (a legacy two-segment name) gets the substrate's own bge-768
    # profile, the model the engine registers every such collection under here and the one ``bypass_fk_seed_chunk``
    # gives a collection it makes (the name-derived write intent would be voyage, which this engine refuses).
    model = embedding_model_for_collection_name(name) or "bge-base-en-v15-768"
    _run_psql(
        "INSERT INTO nexus.catalog_collections "
        "(tenant_id, name, content_type, owner_id, embedding_model, lifecycle_state) "
        f"VALUES ({_lit(ambient_tenant())}, {_lit(name)}, {_lit(fields['content_type'])}, "
        f"{_lit(fields['owner_id'])}, {_lit(model)}, 'live') "
        "ON CONFLICT (tenant_id, name) DO NOTHING;"
    )


def register_real_doc_id(
    *,
    title: str = "aspect fixture doc",
    physical_collection: str = "knowledge__delos",
    owner_name: str = "test-aspect-fixture-owner",
    source_uri: str = "",
) -> str:
    """Register a real ``catalog_documents`` row and return its tumbler.

    hygiene-001-1 (nexus-tk070.p6a follow-on): ``document_aspects.doc_id``
    now carries a REAL foreign key to ``catalog_documents(tenant_id,
    tumbler)`` (``fk_doc_aspects_catalog_doc``, fk-001) — an arbitrary
    string doc_id is rejected engine-side (FK violation), not merely
    discouraged. Any test fixture whose record actually reaches the real
    engine (``upsert`` / ``enqueue``) needs a doc_id that names a document
    that genuinely exists.

    ``register_owner`` is an idempotent upsert (safe to call repeatedly
    with the same ``owner_name`` within one tenant — returns the same
    prefix); ``register`` mints a fresh document each call. No caching
    here — callers that want one shared doc_id per test should memoize
    the result themselves (e.g. keyed on the test's minted
    ``NX_SERVICE_TOKEN``, which is fresh per test via the autouse
    ``t2_service_env`` fixture).
    """
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    with HttpCatalogClient() as cat:
        owner = cat.register_owner(
            owner_name, "repo", repo_hash="test-aspect-fixture-hash",
        )
        # After the owner write: a seed run outside tests/ is refused by the production-write guard at its first
        # write, and the registration's own read must not meet a dead endpoint before that.
        register_seed_collections(physical_collection)
        tumbler = cat.register(
            owner, title,
            content_type="paper",
            physical_collection=physical_collection,
            source_uri=source_uri,
        )
    return str(tumbler)


def give_chunks_a_live_owner(
    collection: str,
    chashes: Iterable[str],
    *,
    title: str = "",
    content_type: str = "knowledge",
    owner_name: str = "test-live-owner-fixture",
) -> str:
    """Register a real catalog document owning *chashes* in *collection*
    and write their manifest rows, so chunks a fixture already wrote through
    a raw T3 write (``upsert_chunks``/``upsert_chunks_with_embeddings``, no
    catalog manifest) have a live owner in their OWN collection.

    RDR-192 Step 5 (bead nexus-wbfpw.10): every content read (search, get,
    getWhere, getEmbeddings, getAllMetadata, list, store-get) now returns
    only chunks with a live own-collection manifest owner — a chunk written
    with no manifest is invisible to those reads. A fixture whose SUBJECT is
    something other than manifest-less visibility itself (embedding drift,
    assignment audit, split-note recovery, ...) calls this right after
    writing its probe chunks so a later read can see them at all.

    Mints a fresh document each call (like :func:`register_real_doc_id`) —
    calling this twice for the same chashes creates two owners rather than
    reusing one, which is fine for a test that seeds once. Returns the new
    document's tumbler as a string.
    """
    ids = [c for c in chashes if c]
    if not ids:
        return ""
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    register_seed_collections(collection)
    with HttpCatalogClient() as cat:
        owner = cat.register_owner(
            owner_name, "repo", repo_hash="test-live-owner-fixture-hash",
        )
        tumbler = cat.register(
            owner, title or f"live-owner fixture for {collection}",
            content_type=content_type,
            physical_collection=collection,
            chunk_count=len(ids),
        )
        cat.write_manifest(
            str(tumbler),
            [{"chash": chash, "position": i} for i, chash in enumerate(ids)],
            collection=collection,
        )
    return str(tumbler)


def active_reader() -> Any:
    """The catalog reader the CLI itself would use, resolved fresh.

    Deliberately not memoised: a cached reader can be a snapshot taken before
    the test's writes (the SQLite reader opens ``mode=ro`` at construction),
    so every read resolves a current one.
    """
    from nexus.commands import catalog as _cat_cmd

    return _cat_cmd._get_catalog()


def count_documents(collection: str | None = None) -> int:
    """Document count via the active reader.

    Replaces ``cat._db.execute("SELECT count(*) FROM documents")``, which has
    no service-mode equivalent.
    """
    reader = active_reader()
    if collection is not None:
        return len(reader.list_by_collection(collection))
    return sum(1 for _ in reader.all_documents())


def documents_by_file_path(file_path: str) -> list[Any]:
    """Every document whose ``file_path`` equals *file_path*, in catalog order.

    Replaces ``cat._db.execute("SELECT <col> FROM documents WHERE file_path =
    ?").fetchall()``. ``find_by_file_path`` is the nearest single-shot public
    equivalent, but it is ``LIMIT 1`` on BOTH substrates
    (``catalog.py::find_by_file_path``, ``HttpCatalogClient.find_by_file_path``),
    so it cannot express the "exactly one row" cardinality that the
    double-registration guards assert — the whole point of those tests is that
    a second row would mean pre-flight and the post-hook both registered. A
    scan states it.

    Scanning is affordable here because the catalogs these run against hold a
    handful of rows: the SQLite arm gets a per-test tmp catalog, and the engine
    arm gets a per-test tenant (``tests/conftest.py::t2_service_env`` mints one
    tenant-bound token per test).
    """
    return [d for d in active_reader().all_documents() if d.file_path == file_path]


def documents_by_title(title: str) -> list[Any]:
    """Every document whose ``title`` equals *title* EXACTLY, via the reader.

    Replaces ``cat._db.execute("SELECT ... FROM documents WHERE title = ?")``.

    Deliberately NOT ``find(title)``: ``find`` is a SUBSTRING search on both
    substrates with no ordering contract, so a title that is a prefix of
    another matches both and the caller's ``[0]`` silently picks whichever
    the backend happened to return first. That exact trap cost a
    misdiagnosis in tests/test_enrich_command.py, where "Enriched Paper"
    also matched "Non-Enriched Paper" and the engine arm reversed the two
    after an update. Exact comparison over ``all_documents()`` has neither
    failure mode.

    nexus-fgxmk later promoted the FTS-then-exact-filter idiom into
    ``HttpCatalogClient.find_by_title_exact``; this scan stays for callers
    that must not depend on the ``/search`` result cap.
    """
    return [d for d in active_reader().all_documents() if d.title == title]


def only_document() -> Any:
    """The single document in the catalog, asserting there is exactly one.

    Replaces ``cat._db.execute("SELECT <col> FROM documents").fetchone()`` in
    tests that register one entry and read a column back. ``fetchone()``
    silently took the first of N; this states the "exactly one" the tests
    already meant.
    """
    docs = list(active_reader().all_documents())
    assert len(docs) == 1, f"expected exactly one document, got {len(docs)}"
    return docs[0]


def seed_manifest_chunks(collection: str, chashes: Iterable[str], *, dim: int | None = None) -> None:
    """Write a stub ``nexus.chunks`` row for each of *chashes* in *collection*.

    RDR-191 Phase 5 (bead nexus-o8dil.29 / nexus-dbzxb): ``fk_catalog_chunks_chunk``
    (catalog-029) now rejects a manifest row naming a ``(tenant, collection, chash)``
    tuple with no matching ``nexus.chunks`` row. A large family of fixtures across
    this suite historically wrote manifest rows with synthetic bookkeeping chashes
    that were never real T3 chunks. This seeds a minimal matching chunk per chash —
    idiom 1 of the collateral-damage sweep (reorder: write the chunk before the
    manifest), mirroring the Java-side sweep's ``vecRepo.upsertChunks(...)`` calls
    ahead of ``catalogRepo.writeManifest(...)`` (see ``ManifestChunkFkTest.java``) —
    so ``write_manifest`` / ``append_manifest_chunks`` / ``atomic_manifest_replace``
    succeed without weakening what the test actually asserts. Chunk TEXT content is
    irrelevant to the FK (it only keys on chash); a deterministic stub is used.

    Idempotent — the server's ``upsert_chunks`` is an UPSERT — so callers may
    seed the same chash more than once (e.g. re-writing a manifest for an
    idempotency test) without consequence.

    Stores zero ``embeddings`` of the collection's registered width, or of *dim* when given (``tests/_chunk_seed.seed_chunks_direct``;
    it was ``HttpVectorClient.upsert_chunks``'s same-model PASSTHROUGH until
    RDR-223 P3.1 took the write off the ownerless route) rather than letting the
    server embed — two
    reasons: (1) it works uniformly for BOTH locally-embeddable collection
    names (``bge-base-en-v15-768`` / ``minilm-l6-v2-384``) and cloud-model
    names (``voyage-*``), which the test substrate's ``onnx-local``
    embedding mode otherwise refuses outright (``HTTP 422: ... has no
    embedder for model 'voyage-context-3'``) — several fixtures (e.g.
    ``test_mcp_server.py``'s ``cloud_mode``-forced collection naming) need
    a real backing chunk in a voyage-named collection with no API key
    available; (2) it is a single deterministic zero-vector, no ONNX
    inference per stub. The embedding VALUES are never asserted on by any
    caller of this helper — only the chash's presence/absence matters to
    the FK.

    RDR-204 Phase 2 fallout (nexus-ft04v.16): the vector WIDTH used to be
    guessed by parsing *collection*'s own model-token segment
    (``dim_for_model_token(segments[2])``) — a pre-Phase-2 assumption that
    the collection's NAME predicts what the engine will dispatch to.
    Phase 2 made the engine resolve dispatch width from the
    ``catalog_collections`` row set at first-touch registration, and on
    THIS test substrate that row is always seeded from the engine's own
    tier-1 embedder (``bge-base-en-v15-768``, 768-dim) regardless of what
    model token the collection's name carries or what backend mode the
    Python client is in — ``test_doc_indexer.py``'s ``_registered_token()``
    root-caused this identically. A name-guessed width of 1024
    (``voyage-*``) or 384 (``minilm-*``) then disagrees with the row's
    real 768 and the passthrough upsert 400s. Default to the box's real
    tier-1 width instead of the name guess; a caller that has arranged
    for the collection to be registered under a genuinely different
    model beforehand (e.g. an explicit ``register_collection`` override)
    passes ``dim=`` to match it.
    """
    from tests._chunk_seed import seed_chunks_direct

    ids = sorted({c for c in chashes if c})
    if not ids:
        return
    # RDR-223 P3.1: substrate SQL, not upsert-chunks. The chunk lands before
    # its manifest row (the FK requires that order), which is exactly the
    # ownerless write the engine refuses from Phase 3 on.
    seed_chunks_direct(
        collection, ids, [f"fk-stub chunk for {c}" for c in ids],
        embeddings=None if dim is None else [[0.0] * dim for _ in ids],
    )


def seed_note_manifest(catalog_doc_id: str, manifest_metadatas: list[dict], *, collection: str) -> None:
    """Write the manifest rows for a note whose chunks a fixture already seeded.

    For a fixture that needs chunk metadata :func:`nexus.catalog.note_write.write_note` cannot
    carry (a backdated ``indexed_at``, a TTL, a hand-shaped ``doc_id``): seed the chunk rows with
    ``tests._chunk_seed.seed_chunks_direct``, then call this. It replaces the direct manifest
    write of the retired split note path (RDR-223, nexus-z0o2p.32) for that purpose: one
    ``atomic_manifest_replace`` with the rows :func:`nexus.catalog.note_write.note_manifest_rows`
    builds, then ``resync_chunk_count_cache``. No verify, no reap, no retry, because no fixture's
    subject is any of them. A fixture whose chunks carry nothing special goes through ``write_note``
    instead, which writes chunks and owner in one request as production does.
    """
    from nexus.catalog.note_write import note_manifest_rows

    rows = note_manifest_rows(manifest_metadatas)
    assert rows, "seed_note_manifest: no chunk_text_hash in the metadatas, nothing to catalog"
    cat = ActiveCatalog()
    cat.atomic_manifest_replace(catalog_doc_id, rows, collection=collection)
    cat.resync_chunk_count_cache(catalog_doc_id)


def _run_psql(sql: str) -> None:
    """Execute *sql* against the test substrate's own PG cluster as its
    superuser (trust auth — ``tests/_engine_substrate.py``'s ``_boot()``
    ``initdb``s with ``--auth=trust`` and no separate credential surface).
    Bypasses RLS (a real superuser connection, not merely FORCE-RLS-exempt).
    Shared by :func:`bypass_fk_seed_chunk` and
    :func:`fk_dropped_for_dangling_seed`.
    """
    import os
    import subprocess

    from tests._engine_substrate import _DBNAME, ensure_engine

    state = ensure_engine()
    proc = subprocess.run(
        [str(state["pg_bin"] / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", state["pg_user"], "-d", _DBNAME, "-v", "ON_ERROR_STOP=1", "-1", "-f", "-"],
        input=sql, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PGCLIENTENCODING": "UTF8"},
    )
    if proc.returncode != 0:
        raise RuntimeError(f"_run_psql: psql failed: {proc.stderr}\nSQL: {sql}")


def bypass_fk_seed_chunk(
    tenant: str, collection: str, chash: str, *, dim: int = 768,
) -> None:
    """Insert a stub ``nexus.chunks`` row directly via ``psql`` — a
    deliberate FK-adjacent bypass for the ONE class of fixture that cannot
    reach ``fk_catalog_chunks_chunk`` satisfaction through any real write
    path (nexus-dbzxb, RDR-191 Phase 5 collateral sweep, idiom 3; Python
    equivalent of the Java sweep's DROP/INSERT/re-ADD CONSTRAINT local
    bypass — see ``ManifestChunkFkTest.java``).

    ``fk_catalog_chunks_chunk`` itself does not care about collection-name
    conformance, only chash PRESENCE — but every real ``/v1/vectors/*`` T3
    write endpoint (``upsert_chunks``, and the since-retired ``put``/``store-put``, WITH or
    WITHOUT the same-model passthrough) enforces RDR-103 four-segment
    naming server-side, unconditionally. A genuinely non-conformant LEGACY
    2-segment collection (the nexus-hmxi grandfathering scenario:
    ``store_put`` resolving into a pre-existing pre-Phase-5 collection
    name) can therefore never get a real backing chunk through ANY
    documented write path — this is the state idiom 1/2 cannot reach.

    Connects as the test substrate's own PG superuser (trust auth, no
    separate credential surface — see ``tests/_engine_substrate.py``'s
    ``_boot()``), which bypasses RLS, so no ``nexus.tenant`` GUC stamp is
    needed. ``ON CONFLICT DO NOTHING`` makes repeat seeding of the same
    chash idempotent, matching :func:`seed_manifest_chunks`'s contract.

    NOTE this INSERTs a real, present ``nexus.chunks`` row — appropriate
    when the test's OWN presence check reads through a separately mocked
    T3 client (e.g. ``test_catalog_cli.py::TestVerifyCommand``, where the
    "damaged" signal comes from a patched ``existing_ids``, never a real
    query against this table). For a test whose SUBJECT is the real
    ``nexus.chunks`` presence itself — a genuinely DANGLING manifest row,
    e.g. ``test_c2_manifest_null_collection_engine.py``'s ghost-document
    fixtures (a real INSERT here would flip "missing" to "present" and
    invert the fixture's own premise; RDR-191 Phase 6, nexus-o8dil.33,
    2026-08-15 retired the engine-side ``manifest_verify_all()``/
    ``manifest_orphans(dim)`` functions this docstring originally named as
    the motivating example, but the seeding idiom itself is unchanged and
    still exercised) — use :func:`fk_dropped_for_dangling_seed` instead.

    nexus-dbzxb round 2 (RDR-191 Phase 5, sibling bead nexus-o8dil.49):
    ``nexus.chunks`` now ALSO carries ``chunks_collection_fk`` (fk-004,
    landed AFTER this function's first version) — ``FOREIGN KEY
    (tenant_id, collection) REFERENCES nexus.catalog_collections (tenant_id,
    name)``. The real ``/v1/vectors/upsert-chunks`` write path used by
    :func:`seed_manifest_chunks` auto-registers the collection row
    server-side (production collection-creation is part of that endpoint's
    contract), so idiom-1/2 callers never see this — but a raw bypass
    INSERT must register the parent stub itself first, mirroring
    ``fk-004-1-reconcile``'s own additive ``INSERT ... ON CONFLICT DO
    NOTHING`` shape (the Java sweep's precedent for this exact FK
    direction). RDR-204 Phase 1 (nexus-f5wwx) added NOT NULL + FK
    constraints on ``content_type``/``owner_id``/``embedding_model``/
    ``lifecycle_state`` (hygiene-002-collection-attributes-walk.xml) —
    ``(tenant_id, name)`` alone no longer satisfies the row; this stub
    now supplies all four with test-fixture-only placeholder values
    (``embedding_model`` keyed off *dim* so it matches an existing
    ``nexus.embedding_models`` row and never trips the FK).
    """
    vec_col = {384: "embedding_384", 768: "embedding_768", 1024: "embedding_1024"}[dim]
    vec_literal = "[" + ",".join(["0"] * dim) + "]"
    # RDR-204 Phase 1 (nexus-f5wwx): this test substrate's engine always
    # boots local mode with the bge-768 profile, regardless of which
    # pgvector dim column this stub chunk uses -- the model here must
    # match the REAL registered profile (what nexus.corpus.
    # effective_embedding_model_for_writes computes) or a real
    # register_collection call on this name later 422s "already
    # registered with a different model". The stub chunk's own dim is
    # an unrelated FK-satisfaction detail (which embedding_<dim> column
    # holds the zero-vector), not a model choice.
    # RDR-225: a model partition holds one vector width (its dimension CHECK) and this
    # substrate registers every collection under the bge-768 profile, so the stub is a
    # 768-wide chunk; a stub of another width would not route to any partition.
    model_for_dim = "bge-base-en-v15-768"
    assert dim == 768, f"stub chunks follow the substrate's bge-768 profile, not dim={dim}"
    sql = (
        "INSERT INTO nexus.catalog_collections "
        "(tenant_id, name, content_type, owner_id, embedding_model, lifecycle_state) "
        f"VALUES ({tenant!r}, {collection!r}, 'knowledge', 'test-seed', "
        f"{model_for_dim!r}, 'live') "
        "ON CONFLICT (tenant_id, name) DO NOTHING;\n"
        # RDR-225: the row's embedding_model is its collection's registered model (the
        # composite foreign key and the partition route both need it), so it is read
        # back from the registry row the statement above just made or found.
        # RDR-229 P3.1: the chunk carries the registry's collection_id beside the name (the CHECK
        # chunks_collection_id_check), read back from the same row.
        "INSERT INTO nexus.chunks (tenant_id, collection, chash, chunk_text, "
        f"{vec_col}, embedding_model, collection_id) VALUES ({tenant!r}, {collection!r}, "
        f"decode({chash!r}, 'hex'), 'fk-bypass-stub', {vec_literal!r}::nexus.vector, "
        "(SELECT embedding_model FROM nexus.catalog_collections "
        f"WHERE tenant_id = {tenant!r} AND name = {collection!r}), "
        "(SELECT collection_id FROM nexus.catalog_collections "
        f"WHERE tenant_id = {tenant!r} AND name = {collection!r})) "
        "ON CONFLICT (tenant_id, collection, chash, embedding_model) DO NOTHING;"
    )
    _run_psql(sql)


@contextmanager
def fk_dropped_for_dangling_seed():
    """Temporarily DROP ``fk_catalog_chunks_chunk`` so a manifest write
    inside the block may reference a chash with NO ``nexus.chunks`` row
    AT ALL — a genuinely, durably dangling row, indistinguishable from
    pre-catalog-029 production data — then restore the constraint
    (re-ADD ... NOT VALID) on exit, even on error.

    nexus-dbzxb (RDR-191 Phase 5 Python collateral sweep, idiom 3): Python
    equivalent of the Java sweep's local bypass (DROP CONSTRAINT IF EXISTS
    / insert / re-ADD NOT VALID — see the RDR-191 Phase 5 T2 implementation
    note). This is the ONLY idiom that produces a row that SURVIVES commit
    while dangling: neither a plain INSERT (the FK is validated, immediate,
    non-deferrable-away, on every write_manifest call) nor
    ``SET CONSTRAINTS ... DEFERRED`` (the two class-B production sites'
    trick — ``nexus.purge_trash`` / ``CatalogRepository.deleteCollectionTxn``)
    can produce one: DEFERRED only postpones the check to COMMIT, and a
    manifest row whose chunk was deleted in the SAME transaction still
    fails that deferred check unless the referencing manifest row is ALSO
    removed before commit — which is exactly what both class-B sites do
    (chunk-then-manifest, both gone by commit), never leaving a dangling
    survivor. A truly dangling row can only be inserted while the
    constraint does not exist at all.

    SAFE only because pytest-xdist workers run tests SEQUENTIALLY within
    one worker process against that worker's OWN engine substrate (each
    worker boots and owns its own PG+JAR — ``tests/_engine_substrate.py``'s
    ``ensure_engine()`` is process-memoized, not machine-shared): no other
    test on this worker can observe the transient constraint-less window.
    Re-ADD is NOT VALID (not re-validated), so the seeded dangling row
    survives the block and the rest of the TEST can observe it, while every
    later write is enforced exactly as before. Only for the rest of the
    test: the seed marks the substrate dirty, and the autouse
    ``_restore_manifest_fk_after_dangling_seed`` fixture in
    ``tests/conftest.py`` calls :func:`restore_fk_after_dangling_seeds` at
    that test's teardown, which deletes the dangling rows and VALIDATEs the
    constraint again (tests-db-isolation, 2026-09-23). Before that restore
    existed the NOT VALID flag outlived the test for the whole process, and
    ``tests/db/test_fk_census.py``'s VALIDATED ground truth failed whenever
    it shared a process with a seeding test. Use this only inside a test
    body, never in a module- or class-scoped fixture: the restore runs after
    the first test that follows the seed.
    """
    # RDR-229 P3.5b: once gate 3 has latched (a fresh install latches in its first process, P4.0) the manifest holds a second key
    # into chunks, the id key, and a dangling row has to get past it too. It is dropped with the name key and put back the same way
    # (NOT VALID, deferrable initially deferred, as Rdr229SwapMove adds it) only when it was there.
    id_key_was_there = _manifest_id_key_exists()
    _run_psql(
        "ALTER TABLE nexus.catalog_document_chunks "
        "DROP CONSTRAINT IF EXISTS fk_catalog_chunks_chunk;"
        + _DROP_MANIFEST_ID_KEY
    )
    _DANGLING_SEED_PENDING[0] = True
    try:
        yield
    finally:
        _run_psql(
            "ALTER TABLE nexus.catalog_document_chunks "
            "ADD CONSTRAINT fk_catalog_chunks_chunk "
            "FOREIGN KEY (tenant_id, collection, chash, embedding_model) "
            "REFERENCES nexus.chunks (tenant_id, collection, chash, embedding_model) "
            "ON UPDATE CASCADE DEFERRABLE INITIALLY IMMEDIATE NOT VALID;"
            + (_ADD_MANIFEST_ID_KEY if id_key_was_there else "")
        )


_DROP_MANIFEST_ID_KEY = "ALTER TABLE nexus.catalog_document_chunks DROP CONSTRAINT IF EXISTS fk_catalog_chunks_chunk_id;"
_ADD_MANIFEST_ID_KEY = (
    "ALTER TABLE nexus.catalog_document_chunks ADD CONSTRAINT fk_catalog_chunks_chunk_id "
    "FOREIGN KEY (tenant_id, collection_id, chash, embedding_model) "
    "REFERENCES nexus.chunks (tenant_id, collection_id, chash, embedding_model) "
    "ON UPDATE CASCADE DEFERRABLE INITIALLY DEFERRED NOT VALID;"
)
_VALIDATE_MANIFEST_ID_KEY = (
    "DO $v$ BEGIN IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint "
    "WHERE conrelid = 'nexus.catalog_document_chunks'::pg_catalog.regclass AND conname = 'fk_catalog_chunks_chunk_id') "
    "THEN ALTER TABLE nexus.catalog_document_chunks VALIDATE CONSTRAINT fk_catalog_chunks_chunk_id; END IF; END $v$;"
)


def _manifest_id_key_exists() -> bool:
    """Whether the manifest's id key into chunks (``fk_catalog_chunks_chunk_id``) is on the substrate: it is once gate 3 has latched."""
    import subprocess

    from tests._engine_substrate import _DBNAME, ensure_engine

    state = ensure_engine()
    proc = subprocess.run(
        [str(state["pg_bin"] / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", state["pg_user"], "-d", _DBNAME, "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c",
         "SELECT count(*) FROM pg_catalog.pg_constraint WHERE conrelid = 'nexus.catalog_document_chunks'::pg_catalog.regclass "
         "AND conname = 'fk_catalog_chunks_chunk_id'"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"_manifest_id_key_exists: psql failed: {proc.stderr}")
    return proc.stdout.strip() == "1"


# Set by fk_dropped_for_dangling_seed, cleared by restore_fk_after_dangling_seeds.
_DANGLING_SEED_PENDING: list[bool] = [False]


def restore_fk_after_dangling_seeds() -> None:
    """Undo what :func:`fk_dropped_for_dangling_seed` left on the
    process-memoized substrate: delete every manifest row with no backing
    ``nexus.chunks`` row, then VALIDATE ``fk_catalog_chunks_chunk``, so the
    schema is again the one Liquibase built. A no-op when no seed ran since
    the last restore.

    Deleting every dangling row, not a recorded list, is exact here: the FK
    was VALIDATED before the seed, so any row that fails it now came from a
    seed. If VALIDATE still fails, psql raises and the calling test's
    teardown errors, which names the leak instead of passing it on.
    """
    if not _DANGLING_SEED_PENDING[0]:
        return
    _DANGLING_SEED_PENDING[0] = False
    _run_psql(
        "DELETE FROM nexus.catalog_document_chunks d "
        "WHERE NOT EXISTS (SELECT 1 FROM nexus.chunks c "
        "WHERE c.tenant_id = d.tenant_id AND c.collection = d.collection "
        "AND c.chash = d.chash AND c.embedding_model = d.embedding_model); "
        "ALTER TABLE nexus.catalog_document_chunks "
        "VALIDATE CONSTRAINT fk_catalog_chunks_chunk;"
        + _VALIDATE_MANIFEST_ID_KEY
    )


def unroutable_write_target() -> Any:
    """A target for a catalog WRITE that is not on ``CATALOG_WRITE_OPS``.

    The historical case was ``set_alias`` (nexus-iltyk): a dedicated method
    that mutated but was never whitelisted, so ``CatalogWriter.__getattr__``
    would not forward it on the SQLite arm. nexus-bt8w8 deleted that method
    (it was byte-identical to ``update(tumbler, alias_of=...)``, which IS
    whitelisted) — callers wanting to write ``alias_of`` now call ``update``
    directly, still through this helper for parity with the substrate split
    below, though ``update`` itself would in fact route through the typed
    writer today. In service mode ``_SharedServiceCatalogHandle`` proxies
    every attribute and therefore performs any write through what the
    factory calls a READER.

    So there is no single object that can do it on both substrates:
      - service: the shared handle, which proxies it (and is what production
        would end up using today, whether or not that is intended)
      - sqlite:  a directly-constructed WRITABLE ``Catalog``, since the
                 factory reader is ``mode=ro``

    This exists so a test can perform such a write on either substrate without
    the facade pretending the typed factories support it. It is deliberately
    ugly and deliberately named: if nexus-iltyk is resolved by whitelisting
    the op, every caller of this should collapse back to ``ActiveCatalog``.
    """
    # The SQLite arm died with the local catalog (nexus-i711w terminal
    # deletion) — the service reader is the only substrate left, so this
    # helper degenerates to active_reader() until nexus-iltyk whitelists
    # the op and callers collapse back to ActiveCatalog.
    return active_reader()


class ActiveCatalog:
    """Read/write facade over whichever catalog backend is live.

    Writes go through ``make_catalog_writer()`` (``CatalogWriter`` on SQLite,
    ``_ServiceCatalogWriter`` on the engine); everything else resolves against
    ``make_catalog_reader()``. The split is keyed on
    :data:`CATALOG_WRITE_OPS`, the same whitelist the daemon write-shim and
    the service writer both enforce, so an op that is not routable as a write
    fails here the way it would in production rather than silently reading.

    A writer is opened and closed per call. That is heavier than holding one,
    and it is what the CLI actually does — every ``nx catalog`` write command
    opens a writer for the duration of the command — so it also keeps the
    test honest about writer lifetime.
    """

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(
                f"ActiveCatalog has no private attribute {name!r}. Raw handles "
                f"(_db, _conn) have no service-mode equivalent — read through "
                f"the public API (see tests._catalog_fixture_ops.count_documents)."
            )
        if name in CATALOG_WRITE_OPS:
            return _WriteOp(name)
        return getattr(active_reader(), name)


class _WriteOp:
    """One whitelisted write, applied through a freshly-opened writer."""

    def __init__(self, op: str) -> None:
        self._op = op

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        from nexus.catalog.factory import make_catalog_writer

        # RDR-229 P3.1: a document names a registered collection, as every production writer arranges
        # first (the engine refuses ``doc/register`` for an unregistered one, 422).
        if self._op == "register":
            register_seed_collections(kwargs.get("physical_collection", ""))
        elif self._op == "register_many":
            docs = args[1] if len(args) > 1 else kwargs.get("docs", [])
            register_seed_collections(*(d.get("physical_collection", "") for d in docs))
        if self._op == "register_collection" and args:
            # RDR-229 P3.8: the client derives nothing from a name any more, so a fixture that registers a
            # collection by a bare name states the four attributes here, the way the client used to.
            from nexus.corpus import collection_registration_kwargs

            kwargs = {**collection_registration_kwargs(args[0]), **kwargs}
        writer = make_catalog_writer()
        try:
            return getattr(writer, self._op)(*args, **kwargs)
        finally:
            writer.close()
