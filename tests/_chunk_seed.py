# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seed ``nexus.chunks`` rows with substrate SQL, never the write routes.

RDR-223 Phase 3 makes ``/v1/vectors/upsert-chunks`` refuse a write whose chashes
have no live manifest row in the collection (``/store-put`` and
``/upsert-reference-only`` are retired and answer 410 Gone). A test that needs a
chunk before its owner exists (the manifest FK ``fk_catalog_chunks_chunk`` demands
the chunk first) or that needs an ORPHAN on purpose (the RDR-192 census, reaper
and gc tests) can therefore no longer go through the write routes. This module is the one place they build that
state instead: an ``INSERT INTO nexus.chunks`` run as ``nexus_svc``
(NOSUPERUSER NOBYPASSRLS) with the tenant GUC set, so FORCE RLS applies.

Tenant safety: the GUC and the row's ``tenant_id`` come from the same value,
so RLS cannot catch a wrong tenant. What does is :func:`seed_chunks_direct`
asserting that an explicit ``tenant=`` equals the tenant the ambient
``NX_SERVICE_TOKEN`` is bound to (the collection is registered through that
token), and the ``chunks_collection_fk`` refusing a collection that tenant has
not registered.

What it deliberately does not do: register a manifest row. The seeded chunk is
ownerless until the test writes one through the catalog writer, exactly the
window the routes used to leave open.

The collection is registered through the same client path the write routes rely
on (:func:`nexus.corpus.ensure_collection_registered`), so the
``catalog_collections`` row carries the content type and model the name implies
rather than a placeholder. The embedding column is the one the REGISTERED
model's dimension selects, as the route's ``dimForCollection`` does, and a
vector of another width is refused. Embeddings default to a zero vector of that
width (the chunk's presence is what most callers need); ``embed=True`` asks the
engine's ``/v1/vectors/embed`` route for the real vector, and ``embeddings=``
stores caller-supplied ones verbatim.

Since nexus-clfse.2 step 5 the INSERT is not written here: this module is a thin caller of ``pg_temp.nx_seed_chunks`` in
``service/src/test/resources/seed/nexus_seed.sql``, the one head-schema seeding file (a chunk into a quarantine collection, or with a
quarantine-only metadata key, is the one seed the file refuses by design and keeps a hand INSERT, :func:`hand_chunks_insert_sql`) (a schema change breaks that file, once, in the
commit that makes it). A call carries the file's text into its own psql session and runs one counted function call, so the file's
row-count assert is the seed's assert. Parity with the route (``PgVectorRepository.upsertChunksInternal``) is pinned by
``tests/test_chunk_seed.py`` through this caller: duplicate ids in one call collapse first-wins, a conflict replaces text and vector,
merges metadata (stored ``||`` incoming), resets ``retention`` to ``'full'`` and restamps ``last_written_at``. Not reproduced:
``write_with_registration_retry``, so a registration swept between this call's registration and its INSERT surfaces as the FK
violation; the twin-key race (below) is retried here, as the engine's TwinKeyUpsert does.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from tests._engine_substrate import ensure_engine

#: The head-schema seeding file (nexus-clfse.2). Test substrates only; never loaded against production.
SEED_FILE = Path(__file__).resolve().parents[1] / "service" / "src" / "test" / "resources" / "seed" / "nexus_seed.sql"


def seed_file_include() -> str:
    """The seed file's text, to put at the head of a psql script: it defines the session's ``pg_temp.nx_seed_*`` functions. Inline, not
    ``\\i <path>``, so the script runs through any psql, including one inside a container that cannot see this checkout."""
    if not SEED_FILE.is_file():
        raise RuntimeError(f"the seed file is missing: {SEED_FILE}")
    return SEED_FILE.read_text(encoding="utf-8").rstrip("\n") + "\n"


def _text_array(values: Sequence[str]) -> str:
    return "ARRAY[" + ", ".join(_lit(v) for v in values) + "]::text[]"

#: A subprocess that seeds chunks (``tests/_hg2dw_hard_kill_child.py``) must
#: reach the PARENT's Postgres: ``ensure_engine()`` is process-memoized, so
#: calling it in a fresh interpreter would boot a second, unrelated substrate.
#: The parent hands the connection facts over in this variable
#: (:func:`substrate_env`); :func:`_pg_state` prefers it.
_PG_ENV = "NX_CHUNK_SEED_PG"
_PG_KEYS = ("pg_bin", "pg_port", "pg_user", "pg_dbname")

#: token -> tenant. A token never changes tenant, so the lookup is cached for
#: the life of the process (one psql per token, not one per call).
_TENANT_BY_TOKEN: dict[str, str] = {}


def substrate_env() -> dict[str, str]:
    """Env entries that let a child process seed chunks into THIS substrate."""
    state = ensure_engine()
    return {_PG_ENV: json.dumps({k: str(state[k]) for k in _PG_KEYS})}


def _pg_state() -> dict:
    raw = os.environ.get(_PG_ENV)
    return json.loads(raw) if raw else ensure_engine()


def _lit(value: str) -> str:
    """A SQL string literal. ``standard_conforming_strings`` is on, so only
    the quote itself needs doubling."""
    if "\x00" in value:
        raise ValueError("a NUL byte cannot be stored in a PG text column")
    return "'" + value.replace("'", "''") + "'"


def _vector_text(vec: Sequence[float]) -> str:
    """A pgvector literal's text, ``[f1,f2,...]``, the form the seed file takes."""
    return "[" + ",".join(repr(float(x)) for x in vec) + "]"


def _psql_superuser(state: dict, sql: str) -> str:
    proc = subprocess.run(
        [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", state["pg_user"], "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-A", "-t", "-q", "-1", "-f", "-"],
        input=sql, capture_output=True, text=True, encoding="utf-8", timeout=60,
        env={**os.environ, "PGCLIENTENCODING": "UTF8"},
    )
    if proc.returncode != 0:
        raise RuntimeError(f"psql failed: {proc.stderr}\nSQL: {sql}")
    return proc.stdout.strip()


def ambient_tenant() -> str:
    """The tenant the process's ``NX_SERVICE_TOKEN`` is bound to.

    The engine binds tenant to the bearer, so the token is the only ambient
    signal. Resolved the way ``AuthFilter`` does: SHA-256 hex of the token
    against ``nexus.service_tokens`` (no RLS on that table), which also works
    in a subprocess that never minted the tenant itself; a token that table does
    not hold is the static bootstrap bearer, tenant ``"default"``. Cached per token.
    """
    token = os.environ["NX_SERVICE_TOKEN"]
    cached = _TENANT_BY_TOKEN.get(token)
    if cached is not None:
        return cached
    digest = hashlib.sha256(token.encode()).hexdigest()
    tenant = _psql_superuser(
        _pg_state(),
        f"SELECT tenant_id FROM nexus.service_tokens WHERE token_hash = {_lit(digest)}",
    )
    if not tenant:
        # Not in nexus.service_tokens: the engine's static NX_SERVICE_TOKEN,
        # a bootstrap any-tenant bearer whose tenant is whatever the client
        # names, "default" for every client that names none (a hermetic
        # engine in tests/db/ runs this way).
        tenant = "default"
    _TENANT_BY_TOKEN[token] = tenant
    return tenant


def registered_dim(tenant: str, collection: str) -> int:
    """The vector width of *collection*'s REGISTERED embedding model."""
    from nexus.db.reconcile import dim_for_model_token

    model = _psql_superuser(
        _pg_state(),
        "SELECT embedding_model FROM nexus.catalog_collections "
        f"WHERE tenant_id = {_lit(tenant)} AND name = {_lit(collection)}",
    )
    if not model:
        raise RuntimeError(f"collection {collection!r} is not registered for tenant {tenant!r}")
    dim = dim_for_model_token(model)
    if dim is None:
        raise RuntimeError(f"collection {collection!r} is registered with unroutable model {model!r}")
    return dim


def collection_id_sql(tenant: str, collection: str) -> str:
    """A scalar subselect for the registry's ``collection_id`` of *(tenant, collection)*.

    RDR-229 P3.1 (nexus-p2m1x.17): a row that names a collection must carry the id beside the name
    (``chunks_collection_id_check`` and its siblings), so every SQL seed stamps it in the same statement,
    the way ``CollectionIdSeeds`` does on the Java side. The registry row must already exist, or the
    subselect is NULL and the CHECK refuses the row.
    """
    return collection_id_for(_lit(tenant), collection)


def collection_id_for(tenant_expr: str, collection: str) -> str:
    """:func:`collection_id_sql` for a statement that derives the tenant from its own ``FROM`` (a seed that
    joins ``nexus.topics`` for it): *tenant_expr* is a SQL expression, a quoted literal or a column such as
    ``topics.tenant_id``, which the subselect compares against the registry row's tenant."""
    return (
        "(SELECT collection_id FROM nexus.catalog_collections "
        f"WHERE tenant_id = {tenant_expr} AND name = {_lit(collection)})"
    )


#: A seed's psql failure that is the twin-key race (see seed_chunks_direct), retried once like the engine's TwinKeyUpsert.
_ID_TWIN_RACE: re.Pattern[str] = re.compile(r'duplicate key value violates unique constraint "\w+_cid_uq"')


_EMBED_COLUMN = {384: "embedding_384", 768: "embedding_768", 1024: "embedding_1024"}

#: The metadata keys only the engine's quarantine functions write; the seed file refuses a chunk that carries one.
_QUARANTINE_KEYS = ("quarantined_at", "quarantined_by", "reaper_quarantined_at", "origin_collection", "origin_collection_id")


def _vector_lit(vec: Sequence[float]) -> str:
    return "'[" + ",".join(repr(float(x)) for x in vec) + "]'::nexus.vector"


def hand_chunks_insert_sql(
    tenant: str,
    collection: str,
    ids: Sequence[str],
    documents: Sequence[str],
    metas: Sequence[dict[str, Any]],
    embeddings: Sequence[Sequence[float]],
) -> str:
    """The hand-written ``INSERT ... ON CONFLICT DO UPDATE`` that :func:`seed_chunks_direct` runs for the seeds the seed file
    refuses by design (nexus-clfse.2): a chunk into a collection whose lifecycle is ``quarantine``, or with a quarantine-only
    metadata key. A quarantine is the engine's own work (``nx_seed_quarantine``); a test that forges one (an untagged row in a shared
    sibling, a marker row) is probing how the engine reads a state the client never produces, and keeps this INSERT. The embedding
    column follows the vectors' width; ids must already be distinct and valid, and the collection registered."""
    dim = len(embeddings[0])
    col = _EMBED_COLUMN[dim]
    # RDR-225: chunks is partitioned by embedding_model and its key carries it, so every row
    # names the model its collection is registered under. Resolved in SQL from the registry
    # row, because a caller that registered the collection has already fixed it there; an
    # unregistered collection yields NULL and the NOT NULL refuses the row, as the old
    # collection foreign key did.
    model = (
        "(SELECT embedding_model FROM nexus.catalog_collections "
        f"WHERE tenant_id = {_lit(tenant)} AND name = {_lit(collection)})"
    )
    cid = collection_id_sql(tenant, collection)
    rows = ",\n".join(
        f"({_lit(tenant)}, {_lit(collection)}, decode({_lit(chash)}, 'hex'), "
        f"{_lit(doc)}, {_vector_lit(vec)}, {_lit(json.dumps(meta))}::jsonb, {model}, {cid})"
        for chash, doc, vec, meta in zip(ids, documents, embeddings, metas, strict=True)
    )
    return (
        "INSERT INTO nexus.chunks "
        f"(tenant_id, collection, chash, chunk_text, {col}, metadata, embedding_model, collection_id)\n"
        f"VALUES {rows}\n"
        "ON CONFLICT (tenant_id, collection, chash, embedding_model) DO UPDATE SET\n"
        f"  chunk_text = EXCLUDED.chunk_text, {col} = EXCLUDED.{col},\n"
        "  metadata = COALESCE(nexus.chunks.metadata, '{}'::jsonb) || EXCLUDED.metadata,\n"
        "  retention = 'full',\n"
        "  last_written_at = now();\n"
    )


def chunks_insert_sql(
    tenant: str,
    collection: str,
    ids: Sequence[str],
    documents: Sequence[str],
    metas: Sequence[dict[str, Any]],
    embeddings: Sequence[Sequence[float]] | None,
) -> str:
    """The psql script :func:`seed_chunks_direct` runs, for callers that execute SQL against a Postgres of their own (the
    hermetic-container gates under ``tests/db/``) rather than the shared substrate: it carries the seed file's text, so it
    must run through ``psql -f -`` and makes one ``pg_temp.nx_seed_chunks`` call. The embedding column and the model come
    from the collection's registry row, not from the vectors' width; *embeddings* ``None`` means the zero vector. The ids
    must be valid, and the collection registered."""
    vectors = "NULL::text[]" if embeddings is None else _text_array([_vector_text(v) for v in embeddings])
    metadata = "ARRAY[" + ", ".join(f"{_lit(json.dumps(m))}::jsonb" for m in metas) + "]::jsonb[]"
    return (
        seed_file_include()
        + f"SELECT pg_temp.nx_seed_chunks({_lit(tenant)}, {_lit(collection)}, {_text_array(ids)}, "
        f"{_text_array(documents)}, {vectors}, {metadata});\n"
    )


def _needs_hand_insert(tenant: str, collection: str, metas: Sequence[dict[str, Any]]) -> bool:
    """True for a seed the seed file refuses by design: the collection's lifecycle is ``quarantine``, or a metadata dict carries a
    quarantine-only key (``quarantined_at`` and its siblings). See :func:`hand_chunks_insert_sql`."""
    lifecycle = _psql_superuser(
        _pg_state(),
        "SELECT lifecycle_state FROM nexus.catalog_collections "
        f"WHERE tenant_id = {_lit(tenant)} AND name = {_lit(collection)}",
    )
    return lifecycle == "quarantine" or any(key in meta for meta in metas for key in _QUARANTINE_KEYS)


def seed_chunks_direct(
    collection: str,
    ids: Sequence[str],
    documents: Sequence[str],
    metadatas: Sequence[dict[str, Any]] | None = None,
    *,
    tenant: str | None = None,
    embeddings: Sequence[Sequence[float]] | None = None,
    embed: bool = False,
) -> None:
    """Insert one ``nexus.chunks`` row per id, with no manifest row.

    *ids* are the full 64-hex chashes (the chunk natural id). The argument
    order mirrors ``HttpVectorClient.upsert_chunks`` so a call site moves by
    swapping the callee. The collection is registered, and vectors embedded,
    through the ambient ``NX_SERVICE_TOKEN``, so that token's tenant is the
    tenant the rows land in. *tenant* is optional and, when given, must equal
    it (``ValueError`` otherwise). A test that switches tokens mid-body must
    also clear ``nexus.corpus._REGISTERED_COLLECTIONS``, as
    ``tests/conftest.py`` does between tests, or a name registered under the
    first tenant reads as registered under the second.

    Duplicate ids in one call collapse first-wins, as the route does. A repeat
    write of an existing ``(tenant, collection, chash)`` replaces the text and
    vector, MERGES metadata (stored ``||`` incoming), sets ``retention`` back
    to ``'full'`` and restamps ``last_written_at``.
    """
    if not ids:
        return
    if len(documents) != len(ids):
        raise ValueError(f"{len(ids)} ids but {len(documents)} documents")
    metas = list(metadatas) if metadatas is not None else [{} for _ in ids]
    if len(metas) != len(ids):
        raise ValueError(f"{len(ids)} ids but {len(metas)} metadatas")
    if embed and embeddings is not None:
        raise ValueError("pass embed=True or embeddings=, not both")
    if embeddings is not None and len(embeddings) != len(ids):
        raise ValueError(f"{len(ids)} ids but {len(embeddings)} embeddings")
    for chash in ids:
        if len(chash) != 64 or any(c not in "0123456789abcdef" for c in chash):
            raise ValueError(f"chunk id {chash!r} is not a 64-char lowercase hex chash")

    ambient = ambient_tenant()
    if tenant is not None and tenant != ambient:
        raise ValueError(
            f"tenant={tenant!r} but NX_SERVICE_TOKEN is bound to {ambient!r}; the collection "
            "is registered and vectors are embedded through that token"
        )
    tenant = ambient

    from nexus.corpus import ensure_collection_registered

    ensure_collection_registered(collection)
    dim = registered_dim(tenant, collection)

    # Duplicate ids in one call collapse first-wins inside the seed file, as in the route.
    if embed:
        from nexus.db.http_vector_client import HttpVectorClient

        embeddings = HttpVectorClient().embed_for_collection(collection, list(documents))
    for vec in embeddings or ():
        if len(vec) != dim:
            raise ValueError(
                f"vector of width {len(vec)} for collection {collection!r}, whose registered "
                f"model routes to {dim}"
            )

    if _needs_hand_insert(tenant, collection, metas):
        # first-wins in-batch dedup, as the file does for the route: ON CONFLICT cannot touch the same row twice in one statement
        seen: set[str] = set()
        keep = [i for i in range(len(ids)) if not (ids[i] in seen or seen.add(ids[i]))]
        ids = [ids[i] for i in keep]
        documents = [documents[i] for i in keep]
        metas = [metas[i] for i in keep]
        vectors = [embeddings[i] for i in keep] if embeddings is not None else [[0.0] * dim for _ in keep]
        insert_sql = hand_chunks_insert_sql(tenant, collection, ids, documents, metas, vectors)
    else:
        insert_sql = chunks_insert_sql(tenant, collection, ids, documents, metas, embeddings)
    script = (
        "BEGIN;\n"
        f"SELECT set_config('nexus.tenant', {_lit(tenant)}, true);\n"
        + insert_sql
        + "COMMIT;\n"
    )
    state = _pg_state()
    cmd = [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
           "-U", "nexus_svc", "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-q", "-f", "-"]
    env = {**os.environ, "PGCLIENTENCODING": "UTF8"}
    proc = subprocess.run(cmd, input=script, capture_output=True, text=True, encoding="utf-8", timeout=130, env=env)
    if proc.returncode != 0 and _ID_TWIN_RACE.search(proc.stderr):
        # RDR-229 P3.3b: a chunks leaf holds the name key and its id twin (<leaf>_cid_uq). ON CONFLICT on the name
        # key absorbs a conflict only on that key, so a concurrent seed of the same row (the indexer writes files from
        # a thread pool; identical files share a chash) trips the twin as a plain 23505. The engine's
        # TwinKeyUpsert retries once for the same reason; by now the winner has committed, so the name key arbitrates.
        proc = subprocess.run(cmd, input=script, capture_output=True, text=True, encoding="utf-8", timeout=130, env=env)
    if proc.returncode != 0:
        raise RuntimeError(
            f"seed_chunks_direct: psql failed ({proc.returncode}) for tenant {tenant!r} "
            f"collection {collection!r}:\n{proc.stderr}"
        )


def merge_chunk_metadata_direct(
    collection: str,
    ids: Sequence[str],
    metadatas: Sequence[dict[str, Any]],
    *,
    tenant: str | None = None,
) -> None:
    """Merge *metadatas* into the metadata of rows that already exist, by SQL, never the route.

    The statement ``/v1/vectors/update-metadata`` runs (``metadata = stored || incoming``, ``last_written_at``
    untouched) without the engine's chunk-key check (RDR-236 Phase 4 Step 2c, nexus-6pfgb.66): a test that
    needs a row shaped the way an older client or another writer left it (keys outside the CHUNK set) cannot
    send those keys through a route that refuses them under ``NX_CHUNK_KEY_CHECK_MODE=enforce``. Unlike
    :func:`seed_chunks_direct` it leaves the row's text, vector and ``retention`` alone, so it can dress a
    row a real write made. Every id must name an existing row of the ambient tenant's *collection*;
    a miss raises, so a stale id cannot pass as a no-op.
    """
    if not ids:
        return
    if len(metadatas) != len(ids):
        raise ValueError(f"{len(ids)} ids but {len(metadatas)} metadatas")
    for chash in ids:
        if len(chash) != 64 or any(c not in "0123456789abcdef" for c in chash):
            raise ValueError(f"chunk id {chash!r} is not a 64-char lowercase hex chash")
    ambient = ambient_tenant()
    if tenant is not None and tenant != ambient:
        raise ValueError(f"tenant={tenant!r} but NX_SERVICE_TOKEN is bound to {ambient!r}")
    tenant = ambient
    first_wins: dict[str, dict[str, Any]] = {}
    for chash, meta in zip(ids, metadatas, strict=True):
        first_wins.setdefault(chash, meta)
    distinct = list(first_wins)
    values = ",\n".join(
        f"(decode({_lit(chash)}, 'hex'), {_lit(json.dumps(meta))}::jsonb)" for chash, meta in first_wins.items()
    )
    script = (
        "BEGIN;\n"
        f"SELECT set_config('nexus.tenant', {_lit(tenant)}, true);\n"
        "WITH u AS (UPDATE nexus.chunks c SET metadata = COALESCE(c.metadata, '{}'::jsonb) || v.m\n"
        f"  FROM (VALUES {values}) AS v(chash, m)\n"
        f"  WHERE c.tenant_id = {_lit(tenant)} AND c.collection = {_lit(collection)} AND c.chash = v.chash\n"
        "  RETURNING 1)\n"
        "SELECT 'merged=' || count(*) FROM u;\n"
        "COMMIT;\n"
    )
    state = _pg_state()
    proc = subprocess.run(
        [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", "nexus_svc", "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-A", "-t", "-q", "-f", "-"],
        input=script, capture_output=True, text=True, encoding="utf-8", timeout=130,
        env={**os.environ, "PGCLIENTENCODING": "UTF8"},
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"merge_chunk_metadata_direct: psql failed ({proc.returncode}) for tenant {tenant!r} "
            f"collection {collection!r}:\n{proc.stderr}"
        )
    merged = next((ln for ln in proc.stdout.splitlines() if ln.startswith("merged=")), "")
    if merged != f"merged={len(distinct)}":
        raise RuntimeError(
            f"merge_chunk_metadata_direct: {merged or 'no count'} for {len(distinct)} distinct ids in "
            f"collection {collection!r} of tenant {tenant!r}: a row is missing"
        )
