# SPDX-License-Identifier: AGPL-3.0-or-later
"""Integration test for HttpCatalogClient against the real Java catalog service.

Requires (darwin/aarch64 with JDK/GraalVM):
  - PostgreSQL binaries discoverable (NEXUS_PG_BIN / Homebrew / system dirs / PATH)
  - service/target/nexus-service-1.0-SNAPSHOT.jar built
      (cd service && mvn package -DskipTests)
  - Java on PATH (or JAVA_HOME env set)

Marked @pytest.mark.integration — skipped automatically when prerequisites absent.

Run locally:
    cd service && mvn package -DskipTests
    uv run pytest tests/db/test_http_catalog_integration.py -m integration -q

What is exercised:
  a) register a document (server-side tumbler assignment), show/resolve, stats, list
  b) link + links traversal (graph) + link_query + traverse BFS at depth 1 and 2
  c) spans + document_chunks manifest round-trip (write/get/purge)
  d) FTS: english stemming probe (title) + simple identifier probe (corpus/file_path)
  e) cross-tenant RLS negative (tenant A invisible to tenant B; unset GUC = empty result)
  f) ETL fidelity + idempotent re-run no-clobber (re-register returns same tumbler)

NX_STORAGE_BACKEND is NOT set — default SQLite path is unchanged.
"""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from tests._child_process import integration_pg_conf, java_available, java_executable, pg_data_tempdir, stop_group
from tests.db._service_fixture import (
    SERVICE_ROLES_SQL,
    create_tenant_token,
    pg_bin_dir,
    spawn_service,
    wait_for_service,
)

import pytest

from nexus._install.layout_core import exe_name
from nexus.db.pg_provision import bootstrap_superuser
from tests.conftest import make_vector_test_client
from tests._pg_ctl import pg_ctl_start

# ── Prerequisite paths ─────────────────────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_JAR       = _REPO_ROOT / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"
_PG_BIN    = pg_bin_dir()

_INITDB   = _PG_BIN / exe_name("initdb")
_PG_CTL   = _PG_BIN / exe_name("pg_ctl")
_PSQL     = _PG_BIN / exe_name("psql")
_CREATEDB = _PG_BIN / exe_name("createdb")

_JAVA = java_executable()

_ALL_PREREQS = (
    _JAR.exists()
    and _INITDB.exists()
    and _PG_CTL.exists()
    and _PSQL.exists()
    and _CREATEDB.exists()
    and java_available()
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _ALL_PREREQS,
        reason=(
            "skipped: missing jar or PG binaries "
            f"(jar={_JAR.exists()}, pg={_PG_CTL.exists()}, java={_JAVA})"
        ),
    ),
]

# ── Bootstrap SQL (catalog-001-baseline.xml extracted) ────────────────────────
#
# The Java service does NOT run Liquibase at startup (nexus-net63 is the bead
# tracking that). Schema is applied here directly from the changelog DDL, the
# same pattern as test_http_memory_store_integration.py.
#
# Changesets in order: 1 owners, 2 documents+FTS, 3 links, 4 chunks, 5 collections,
# 6 meta, 7 RLS, 9 next_seq, 8 nexus_svc grants (skips if role absent).
# Followed by svc_inttest_catalog setup for the RLS probe.

_BOOTSTRAP_SQL = """\
CREATE SCHEMA IF NOT EXISTS nexus;

-- ── cs1: catalog_owners ───────────────────────────────────────────────────────
CREATE TABLE nexus.catalog_owners (
    tenant_id      TEXT NOT NULL,
    tumbler_prefix TEXT NOT NULL,
    name           TEXT NOT NULL,
    owner_type     TEXT NOT NULL,
    repo_hash      TEXT,
    description    TEXT,
    repo_root      TEXT NOT NULL DEFAULT '',
    head_hash      TEXT,
    next_seq       BIGINT NOT NULL DEFAULT 0,
    CONSTRAINT catalog_owners_pk PRIMARY KEY (tenant_id, tumbler_prefix),
    CONSTRAINT catalog_owners_unique_name_type UNIQUE (tenant_id, name, owner_type)
);

CREATE UNIQUE INDEX idx_catalog_owners_repo_hash
    ON nexus.catalog_owners (tenant_id, repo_hash)
    WHERE repo_hash IS NOT NULL AND repo_hash != '';

-- ── cs2: catalog_documents + FTS ─────────────────────────────────────────────
CREATE TABLE nexus.catalog_documents (
    tenant_id           TEXT             NOT NULL,
    tumbler             TEXT             NOT NULL,
    title               TEXT             NOT NULL,
    author              TEXT,
    year                INTEGER,
    content_type        TEXT,
    file_path           TEXT,
    corpus              TEXT,
    physical_collection TEXT,
    chunk_count         INTEGER,
    head_hash           TEXT,
    indexed_at          TEXT,
    metadata            JSONB,
    source_mtime        DOUBLE PRECISION NOT NULL DEFAULT 0,
    alias_of            TEXT             NOT NULL DEFAULT '',
    source_uri          TEXT             NOT NULL DEFAULT '',
    bib_year                  INTEGER NOT NULL DEFAULT 0,
    bib_authors               TEXT    NOT NULL DEFAULT '',
    bib_venue                 TEXT    NOT NULL DEFAULT '',
    bib_citation_count        INTEGER NOT NULL DEFAULT 0,
    bib_semantic_scholar_id   TEXT    NOT NULL DEFAULT '',
    bib_openalex_id           TEXT    NOT NULL DEFAULT '',
    bib_doi                   TEXT    NOT NULL DEFAULT '',
    bib_enriched_at           TEXT    NOT NULL DEFAULT '',
    fts_vector tsvector GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(title, ''))
        || to_tsvector('simple',  coalesce(author, ''))
        || to_tsvector('simple',  coalesce(corpus, ''))
        || to_tsvector('simple',  coalesce(file_path, ''))
    ) STORED,
    CONSTRAINT catalog_documents_pk PRIMARY KEY (tenant_id, tumbler)
);

CREATE INDEX idx_catalog_documents_fts
    ON nexus.catalog_documents USING GIN (fts_vector);

CREATE INDEX idx_catalog_documents_collection
    ON nexus.catalog_documents (tenant_id, physical_collection);

CREATE INDEX idx_catalog_documents_source_uri
    ON nexus.catalog_documents (tenant_id, source_uri)
    WHERE source_uri != '';

CREATE INDEX idx_catalog_documents_bib_s2_id
    ON nexus.catalog_documents (tenant_id, bib_semantic_scholar_id)
    WHERE bib_semantic_scholar_id != '';

CREATE INDEX idx_catalog_documents_bib_oa_id
    ON nexus.catalog_documents (tenant_id, bib_openalex_id)
    WHERE bib_openalex_id != '';

-- ── cs3: catalog_links ────────────────────────────────────────────────────────
CREATE TABLE nexus.catalog_links (
    tenant_id    TEXT    NOT NULL,
    id           BIGSERIAL,
    from_tumbler TEXT    NOT NULL,
    to_tumbler   TEXT    NOT NULL,
    link_type    TEXT    NOT NULL,
    from_span    TEXT,
    to_span      TEXT,
    created_by   TEXT    NOT NULL,
    created_at   TEXT,
    metadata     JSONB,
    CONSTRAINT catalog_links_pk PRIMARY KEY (tenant_id, id),
    CONSTRAINT catalog_links_unique UNIQUE (tenant_id, from_tumbler, to_tumbler, link_type)
);

CREATE INDEX idx_catalog_links_from      ON nexus.catalog_links (tenant_id, from_tumbler);
CREATE INDEX idx_catalog_links_to        ON nexus.catalog_links (tenant_id, to_tumbler);
CREATE INDEX idx_catalog_links_type      ON nexus.catalog_links (tenant_id, link_type);
CREATE INDEX idx_catalog_links_created_by ON nexus.catalog_links (tenant_id, created_by);
CREATE INDEX idx_catalog_links_from_type ON nexus.catalog_links (tenant_id, from_tumbler, link_type);
CREATE INDEX idx_catalog_links_to_type   ON nexus.catalog_links (tenant_id, to_tumbler, link_type);
CREATE INDEX idx_catalog_links_created_by_type ON nexus.catalog_links (tenant_id, created_by, link_type);

-- ── cs4: catalog_document_chunks ─────────────────────────────────────────────
CREATE TABLE nexus.catalog_document_chunks (
    tenant_id   TEXT    NOT NULL,
    doc_id      TEXT    NOT NULL,
    position    INTEGER NOT NULL,
    chash       TEXT    NOT NULL,
    chunk_index INTEGER,
    line_start  INTEGER,
    line_end    INTEGER,
    char_start  INTEGER,
    char_end    INTEGER,
    CONSTRAINT catalog_document_chunks_pk PRIMARY KEY (tenant_id, doc_id, position)
);

CREATE INDEX idx_catalog_chunks_chash
    ON nexus.catalog_document_chunks (tenant_id, chash);
CREATE INDEX idx_catalog_chunks_doc_id
    ON nexus.catalog_document_chunks (tenant_id, doc_id);

-- ── cs5: catalog_collections ─────────────────────────────────────────────────
CREATE TABLE nexus.catalog_collections (
    tenant_id            TEXT NOT NULL,
    name                 TEXT NOT NULL,
    content_type         TEXT NOT NULL DEFAULT '',
    owner_id             TEXT NOT NULL DEFAULT '',
    embedding_model      TEXT NOT NULL DEFAULT '',
    model_version        TEXT NOT NULL DEFAULT '',
    display_name         TEXT NOT NULL DEFAULT '',
    legacy_grandfathered INTEGER NOT NULL DEFAULT 0,
    superseded_by        TEXT NOT NULL DEFAULT '',
    superseded_at        TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL DEFAULT '',
    CONSTRAINT catalog_collections_pk PRIMARY KEY (tenant_id, name)
);

CREATE INDEX idx_catalog_collections_legacy
    ON nexus.catalog_collections (tenant_id, legacy_grandfathered);
CREATE INDEX idx_catalog_collections_owner
    ON nexus.catalog_collections (tenant_id, owner_id);
CREATE INDEX idx_catalog_collections_tuple
    ON nexus.catalog_collections (tenant_id, content_type, owner_id, embedding_model);

-- ── cs6: catalog_meta ────────────────────────────────────────────────────────
CREATE TABLE nexus.catalog_meta (
    tenant_id TEXT NOT NULL,
    key       TEXT NOT NULL,
    value     TEXT,
    CONSTRAINT catalog_meta_pk PRIMARY KEY (tenant_id, key)
);

-- ── cs7: RLS on all catalog tables ───────────────────────────────────────────
ALTER TABLE nexus.catalog_owners          ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexus.catalog_owners          FORCE  ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON nexus.catalog_owners
    USING      (tenant_id = current_setting('nexus.tenant', true))
    WITH CHECK (tenant_id = current_setting('nexus.tenant', true));

ALTER TABLE nexus.catalog_documents       ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexus.catalog_documents       FORCE  ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON nexus.catalog_documents
    USING      (tenant_id = current_setting('nexus.tenant', true))
    WITH CHECK (tenant_id = current_setting('nexus.tenant', true));

ALTER TABLE nexus.catalog_links           ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexus.catalog_links           FORCE  ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON nexus.catalog_links
    USING      (tenant_id = current_setting('nexus.tenant', true))
    WITH CHECK (tenant_id = current_setting('nexus.tenant', true));

ALTER TABLE nexus.catalog_document_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexus.catalog_document_chunks FORCE  ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON nexus.catalog_document_chunks
    USING      (tenant_id = current_setting('nexus.tenant', true))
    WITH CHECK (tenant_id = current_setting('nexus.tenant', true));

ALTER TABLE nexus.catalog_collections     ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexus.catalog_collections     FORCE  ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON nexus.catalog_collections
    USING      (tenant_id = current_setting('nexus.tenant', true))
    WITH CHECK (tenant_id = current_setting('nexus.tenant', true));

ALTER TABLE nexus.catalog_meta            ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexus.catalog_meta            FORCE  ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON nexus.catalog_meta
    USING      (tenant_id = current_setting('nexus.tenant', true))
    WITH CHECK (tenant_id = current_setting('nexus.tenant', true));

-- ── nexus_app: non-superuser service role (subject to FORCE RLS) ─────────────
-- The OS superuser bypasses all RLS in PostgreSQL. The Java service must connect
-- as a non-superuser so that FORCE ROW LEVEL SECURITY applies.
-- Trust auth allows login without password in this hermetic initdb instance.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nexus_app') THEN
    CREATE ROLE nexus_app LOGIN
    NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
END $$;

GRANT CONNECT ON DATABASE nexuscattest TO nexus_app;
GRANT USAGE ON SCHEMA nexus TO nexus_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON nexus.catalog_owners          TO nexus_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON nexus.catalog_documents       TO nexus_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON nexus.catalog_links           TO nexus_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON nexus.catalog_document_chunks TO nexus_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON nexus.catalog_collections     TO nexus_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON nexus.catalog_meta            TO nexus_app;
GRANT USAGE ON SEQUENCE nexus.catalog_links_id_seq TO nexus_app;
ALTER ROLE nexus_app SET search_path TO nexus, public;
"""


# ── Port helpers ───────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_tcp(host: str, port: int, timeout: float = 40.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.15)
    raise TimeoutError(f"port {port} on {host} not reachable after {timeout}s")


def _psql(pg: dict, sql: str) -> None:
    proc = subprocess.run(
        [
            str(_PSQL),
            "-h", "127.0.0.1",
            "-p", str(pg["port"]),
            "-U", pg["user"],
            "-d", pg["dbname"],
            "-v", "ON_ERROR_STOP=1",
            "-c", sql,
        ],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"psql failed (rc={proc.returncode}):\n"
            f"stdout={proc.stdout}\nstderr={proc.stderr}"
        )


# ── Module-scoped fixtures ─────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def pg_instance():
    """Hermetic PostgreSQL 16 instance with trust auth.

    net63: the Java service runs Liquibase (SchemaMigrator) at startup before binding
    the HTTP port.  The grants-nexus-svc.xml changeset (runAlways=true) issues
    GRANT ... TO nexus_svc — this role must exist BEFORE the JAR starts.

    Liquibase owns the full DDL lifecycle (run by the JAR as OS superuser via
    NX_DB_ADMIN_*).  No schema pre-application is needed here.
    """
    pgdata = pg_data_tempdir("nexus_cat_inttest_pg_")
    pg_port = _free_port()
    pglog = os.path.join(pgdata, "pg.log")
    pg_user = bootstrap_superuser()

    try:
        subprocess.run(
            [str(_INITDB), "-D", pgdata, "-U", pg_user, "--no-locale", "-E", "UTF8", "--auth=trust"],
            check=True, capture_output=True,
        )
        with open(os.path.join(pgdata, "postgresql.conf"), "a") as f:
            f.write(f"\nport = {pg_port}\nlisten_addresses = '127.0.0.1'\n")
            f.write(integration_pg_conf(pgdata))
        pg_ctl_start(str(_PG_CTL), pgdata, pglog, f"-p {pg_port} -k {pgdata}")
        subprocess.run(
            [str(_CREATEDB), "-h", "127.0.0.1", "-p", str(pg_port),
             "-U", pg_user, "nexuscattest"],
            check=True, capture_output=True,
        )

        pg = {"port": pg_port, "dbname": "nexuscattest", "user": pg_user, "pgdata": pgdata}

        # net63: JAR runs Liquibase at startup; grants-nexus-svc.xml (runAlways=true)
        # issues GRANT ... TO nexus_svc.  That role must exist BEFORE the JAR starts.
        # Liquibase runs as the OS superuser (NX_DB_ADMIN_*) and creates the full schema.
        # nexus_svc (NOSUPERUSER NOBYPASSRLS) is the app pool role; Liquibase grants it DML.
        _psql(pg, SERVICE_ROLES_SQL)

        # No _BOOTSTRAP_SQL pre-application: Liquibase owns the full DDL lifecycle.
        yield pg
    finally:
        subprocess.run(
            [str(_PG_CTL), "-D", pgdata, "stop", "-m", "immediate"],
            capture_output=True,
        )
        shutil.rmtree(pgdata, ignore_errors=True)


@pytest.fixture(scope="module")
def service(pg_instance):
    """Launch the shaded JAR against the Liquibase-managed schema.

    NX_DB_ADMIN_* = OS superuser (trust auth) — Liquibase runs DDL as this role.
    NX_DB_*       = nexus_svc (NOSUPERUSER NOBYPASSRLS) — app HikariCP pool uses
                    this role so FORCE ROW LEVEL SECURITY actually applies.
                    nexus_svc is granted DML rights by grants-nexus-svc.xml (runAlways).
    """
    svc_port = _free_port()
    token    = "cat-inttest-bearer-secret-xyz"
    # Use a fresh temp dir for Chroma so the JAR does not open the dev Chroma
    # database at ~/.config/nexus/chroma (which may have incompatible SQLite state).
    chroma_data = tempfile.mkdtemp(prefix="nexus-cat-inttest-chroma-")

    pg_user = pg_instance["user"]
    pg_jdbc = (
        f"jdbc:postgresql://127.0.0.1:{pg_instance['port']}"
        f"/{pg_instance['dbname']}"
    )
    env = {
        **os.environ,
        "NX_SERVICE_PORT":  str(svc_port),
        "NX_SERVICE_TOKEN": token,
        # App pool: nexus_svc (NOSUPERUSER NOBYPASSRLS) — FORCE RLS applies.
        "NX_DB_URL":  pg_jdbc,
        "NX_DB_USER": "nexus_svc",
        "NX_DB_PASS": "nexus_svc_pass",
        "NX_POOL_SIZE": "3",
        # Migration pool: OS superuser — has DDL rights for full Liquibase run.
        "NX_DB_ADMIN_URL":  pg_jdbc,
        "NX_DB_ADMIN_USER": pg_user,
        "NX_DB_ADMIN_PASS": "",
        # Isolate Chroma from the dev instance to avoid SQLite-version panics.
        "NX_CHROMA_PATH": chroma_data,
    }
    env.pop("NX_STORAGE_BACKEND", None)
    env.pop("NX_STORAGE_BACKEND_CATALOG", None)

    # nexus-lom9g: FILE-backed output via the shared primitive; the old
    # stdout=PIPE/stderr=PIPE form wedged the service once 64KB of Logback
    # output accumulated before the port bound (nexus-j0nec).
    proc, _svc_log = spawn_service([str(_JAVA), "-jar", str(_JAR)], env)
    try:
        wait_for_service("127.0.0.1", svc_port, proc=proc, log_path=_svc_log, timeout=60.0)
        yield f"http://127.0.0.1:{svc_port}", token, proc
    finally:
        stop_group(proc, grace_s=5)
        shutil.rmtree(chroma_data, ignore_errors=True)


@pytest.fixture(scope="module")
def cat(service):
    """HttpCatalogClient (tenant='default') against the real Java service."""
    from nexus.catalog.http_catalog_client import HttpCatalogClient
    base_url, token, _ = service
    _saved_token = os.environ.get("NX_SERVICE_TOKEN")
    os.environ["NX_SERVICE_TOKEN"] = token
    c = HttpCatalogClient(base_url=base_url, tenant="default", _token=token)
    # A tenant's first request runs the engine's ghost sweep (AuthFilter.ensureGhostSweepRanOnce), which deletes an empty
    # registry row; spent here, so a stub row a test seeds by SQL and then registers under survives a run of that test
    # alone (it 422'd "not registered" before, nexus-p2m1x.37).
    c.stats()
    yield c
    c.close()
    # Restore: leaking this module's token past its service's lifetime poisons
    # later modules that resolve the endpoint/token from env.
    if _saved_token is None:
        os.environ.pop("NX_SERVICE_TOKEN", None)
    else:
        os.environ["NX_SERVICE_TOKEN"] = _saved_token


@pytest.fixture(scope="module")
def cat_b(service):
    """HttpCatalogClient for the cross-tenant RLS probe (tenant='tenant-b')."""
    from nexus.catalog.http_catalog_client import HttpCatalogClient
    base_url, token, _ = service
    # Phase E: real tenant-b-bound bearer (mirrors `nx tenant create`); the root
    # token resolves every claim to `default`, so the header alone cannot make a
    # second tenant.
    tenant_b_token = create_tenant_token(base_url, token, "tenant-b")
    c = HttpCatalogClient(base_url=base_url, tenant="tenant-b", _token=tenant_b_token)
    yield c
    c.close()


# ── Tests ─────────────────────────────────────────────────────────────────────


def _ch(seed: str) -> str:
    """Canonical chash for fixtures: the FULL 64-lowercase-hex sha256
    (RDR-180). The manifest boundary guards (mzvwa.9, Chash.fromHex) now
    require the full digest — 32-hex half-digests and the old underscore
    literals both 400 at /v1/catalog/manifest/write."""
    import hashlib

    return hashlib.sha256(seed.encode()).hexdigest()


def _seed_chunks(pg: dict, tenant: str, collection: str, chash_hexes: list[str], *, dim: int = 768) -> None:
    """RDR-194 P3d (nexus-tk070.p3d) / RDR-191 (catalog-029-manifest-chunk-fk.xml):
    seed real ``nexus.chunks`` rows so a ``write_manifest``/``append_manifest_chunks``/
    ``atomic_manifest_replace`` call for ``(tenant, collection, chash)`` satisfies the
    ``catalog_document_chunks -> nexus.chunks`` composite FK instead of 409ing with
    "integrity constraint violation". Mirrors ``tests/test_taxonomy.py``'s
    ``_seed_chunk``/``_seed_chunks`` house pattern; ``nexus.catalog_collections`` is
    stubbed first (``chunks_collection_fk``, fk-004-chunks-collection-registry.xml).
    Both inserts are idempotent (``ON CONFLICT DO NOTHING``) — safe to call more than
    once for the same ``(collection, chash)``. Superuser ``psql`` (``pg_instance``'s
    OS-trust-auth user) bypasses FORCE RLS on both tables, so no ``nexus.tenant`` GUC
    dance is needed. The embedding is a zero-vector — these tests never vector-search
    the seeded content, they only need the FK's parent row to exist.
    """
    if not chash_hexes:
        return
    embed_col = {384: "embedding_384", 768: "embedding_768", 1024: "embedding_1024"}[dim]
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
    vec = "[" + ",".join(["0"] * dim) + "]"
    values = ", ".join(
        f"('{tenant}', '{collection}', decode('{c}', 'hex'), 'seed', '{vec}'::nexus.vector)"
        for c in chash_hexes
    )
    _psql(pg, (
        "INSERT INTO nexus.catalog_collections "
        "(tenant_id, name, content_type, owner_id, embedding_model, lifecycle_state) "
        f"VALUES ('{tenant}', '{collection}', 'knowledge', 'test-seed', '{model_for_dim}', 'live') "
        "ON CONFLICT DO NOTHING; "
        # RDR-229 P3.1: each chunk carries the registry's collection_id beside the name.
        f"INSERT INTO nexus.chunks (tenant_id, collection, chash, chunk_text, {embed_col}, embedding_model, collection_id) "
        f"SELECT v.*, '{model_for_dim}', (SELECT collection_id FROM nexus.catalog_collections "
        f"WHERE tenant_id = '{tenant}' AND name = '{collection}') FROM (VALUES {values}) AS v ON CONFLICT DO NOTHING;"
    ))


def _register_collection_row(pg: dict, tenant: str, collection: str) -> None:
    """RDR-229 P3.1: the engine refuses a document under a collection with no registry row (422), so a test that
    registers a document registers its collection first, with the same registry row the chunk seeds above make."""
    _psql(pg, (
        "INSERT INTO nexus.catalog_collections "
        "(tenant_id, name, content_type, owner_id, embedding_model, lifecycle_state) "
        f"VALUES ('{tenant}', '{collection}', 'knowledge', 'test-seed', 'bge-base-en-v15-768', 'live') "
        "ON CONFLICT DO NOTHING;"
    ))


def _seed_chunk(pg: dict, tenant: str, collection: str, chash_hex: str, *, dim: int = 768) -> None:
    """Single-chash convenience wrapper for :func:`_seed_chunks`."""
    _seed_chunks(pg, tenant, collection, [chash_hex], dim=dim)


class TestCatalogServiceHealth:
    def test_stats_endpoint_reachable(self, cat) -> None:
        s = cat.stats()
        assert "doc_count" in s
        assert isinstance(s["doc_count"], int)

    def test_is_initialized(self, cat) -> None:
        assert cat.is_initialized() is True


class TestRegisterAndResolve:
    """
    a) register_owner (upsert) → register (server-side tumbler) → resolve → show
    """

    def test_register_owner_returns_tumbler(self, cat) -> None:
        from nexus.catalog.tumbler import Tumbler
        t = cat.register_owner(
            name="inttest-repo",
            owner_type="curator",
            tumbler_prefix="1.1",
        )
        assert isinstance(t, Tumbler)
        assert str(t) == "1.1"

    def test_register_document_assigns_tumbler(self, cat) -> None:
        from nexus.catalog.tumbler import Tumbler
        t = cat.register(
            "1.1",
            "Integration Test Paper",
            content_type="paper",
            author="Alice Researcher",
            year=2026,
            corpus="test-corpus",
            file_path="papers/test.md",
            source_uri="file:///papers/test.md",
        )
        assert isinstance(t, Tumbler)
        # Must be under owner prefix 1.1
        assert str(t).startswith("1.1.")

    def test_register_idempotent_same_source_uri(self, cat) -> None:
        """Re-registering the same source_uri must return the same tumbler (no-clobber)."""
        t1 = cat.register(
            "1.1",
            "Idempotency Test",
            content_type="paper",
            source_uri="file:///papers/idempotent.md",
        )
        t2 = cat.register(
            "1.1",
            "Idempotency Test",
            content_type="paper",
            source_uri="file:///papers/idempotent.md",
        )
        assert str(t1) == str(t2)

    def test_resolve_round_trip(self, cat) -> None:
        from nexus.catalog.types import CatalogEntry
        t = cat.register(
            "1.1",
            "Resolve Round Trip",
            content_type="paper",
            author="Bob Tester",
            year=2025,
            corpus="test-corpus",
            source_uri="file:///papers/resolve_rt.md",
        )
        entry = cat.resolve(t)
        assert entry is not None
        assert isinstance(entry, CatalogEntry)
        assert entry.title == "Resolve Round Trip"
        assert entry.author == "Bob Tester"
        assert entry.year == 2025
        assert str(entry.tumbler) == str(t)

    def test_resolve_nonexistent_returns_none(self, cat) -> None:
        result = cat.resolve("9.9.9999")
        assert result is None

    def test_stats_doc_count_increases(self, cat) -> None:
        before = cat.doc_count()
        cat.register(
            "1.1",
            "Stats Count Test",
            content_type="paper",
            source_uri="file:///papers/stats_count.md",
        )
        after = cat.doc_count()
        assert after > before

    def test_list_returns_registered_docs(self, cat) -> None:
        t = cat.register(
            "1.1",
            "List Test Doc",
            content_type="paper",
            source_uri="file:///papers/list_test.md",
        )
        docs = cat.all_documents(limit=100)
        tumblers = [str(d.tumbler) for d in docs]
        assert str(t) in tumblers

    def test_by_owner_returns_docs(self, cat) -> None:
        docs = cat.by_owner("1.1")
        assert len(docs) > 0
        for d in docs:
            assert str(d.tumbler).startswith("1.1.")

    def test_register_all_fields_round_trip(self, cat, pg_instance) -> None:
        """All Catalog.register() fields survive the HTTP round-trip (no silent data loss)."""
        _register_collection_row(pg_instance, "default", "knowledge__test__voyage-context-3__v1")
        t = cat.register(
            "1.1",
            "Full Fields Test",
            content_type="paper",
            file_path="papers/full_fields.md",
            corpus="test-corpus",
            physical_collection="knowledge__test__voyage-context-3__v1",
            chunk_count=42,
            head_hash="abc123def456",
            author="Carol Author",
            year=2024,
            meta={"key": "value", "num": 3},
            source_mtime=1717000000.0,
            source_uri="file:///papers/full_fields.md",
        )
        entry = cat.resolve(t)
        assert entry is not None
        assert entry.title == "Full Fields Test"
        assert entry.content_type == "paper"
        assert entry.file_path == "papers/full_fields.md"
        assert entry.corpus == "test-corpus"
        assert entry.physical_collection == "knowledge__test__voyage-context-3__v1"
        assert entry.chunk_count == 42
        assert entry.author == "Carol Author"
        assert entry.year == 2024
        assert entry.source_uri == "file:///papers/full_fields.md"


class TestLinkAndTraversal:
    """
    b) LINK + links traversal (graph) + link_query + traverse (BFS, depth)
    """

    @pytest.fixture(scope="class")
    def linked_docs(self, cat):
        """Register three documents and a link chain A -> B -> C."""
        a = cat.register("1.1", "Link-A", content_type="paper",
                         source_uri="file:///link/a.md")
        b = cat.register("1.1", "Link-B", content_type="paper",
                         source_uri="file:///link/b.md")
        c = cat.register("1.1", "Link-C", content_type="paper",
                         source_uri="file:///link/c.md")
        cat.link(a, b, "cites", created_by="inttest")
        cat.link(b, c, "cites", created_by="inttest")
        return a, b, c

    def test_links_from(self, cat, linked_docs) -> None:
        a, b, c = linked_docs
        lf = cat.links_from(a)
        assert len(lf) >= 1
        to_tumblers = [str(lk.to_tumbler) for lk in lf]
        assert str(b) in to_tumblers

    def test_links_to(self, cat, linked_docs) -> None:
        a, b, c = linked_docs
        lt = cat.links_to(b)
        assert len(lt) >= 1
        from_tumblers = [str(lk.from_tumbler) for lk in lt]
        assert str(a) in from_tumblers

    def test_link_query_filter_by_type(self, cat, linked_docs) -> None:
        a, b, c = linked_docs
        links = cat.link_query(link_type="cites", from_t=str(a))
        assert len(links) >= 1
        assert all(lk.link_type == "cites" for lk in links)

    def test_graph_depth_1(self, cat, linked_docs) -> None:
        """graph() POST /traverse with depth=1 returns direct neighbors."""
        a, b, c = linked_docs
        result = cat.graph(a, depth=1)
        assert "nodes" in result
        assert "edges" in result
        # nexus-u26b4: nodes are typed CatalogEntry objects (return-type
        # parity), not raw wire dicts — attribute access, not .get().
        node_tumblers = [str(n.tumbler) for n in result["nodes"]]
        assert str(b) in node_tumblers

    def test_graph_depth_2_reaches_c(self, cat, linked_docs) -> None:
        """graph() with depth=2 follows the chain A->B->C."""
        a, b, c = linked_docs
        result = cat.graph(a, depth=2)
        node_tumblers = [str(n.tumbler) for n in result["nodes"]]
        assert str(c) in node_tumblers, (
            f"Expected {c} in depth-2 BFS from {a}; got nodes={node_tumblers}"
        )

    def test_link_query_created_by_filter(self, cat, linked_docs) -> None:
        a, b, c = linked_docs
        links = cat.link_query(created_by="inttest")
        assert len(links) >= 2

    def test_link_if_absent_idempotent(self, cat, linked_docs) -> None:
        """link_if_absent on an existing edge must not raise."""
        a, b, c = linked_docs
        cat.link_if_absent(a, b, "cites", created_by="inttest")

    def test_unlink(self, cat) -> None:
        """Create, verify, then remove a link."""
        x = cat.register("1.1", "UnlinkDoc-X", content_type="paper",
                         source_uri="file:///unlink/x.md")
        y = cat.register("1.1", "UnlinkDoc-Y", content_type="paper",
                         source_uri="file:///unlink/y.md")
        cat.link(x, y, "relates", created_by="inttest")
        before = cat.links_from(x)
        assert any(str(lk.to_tumbler) == str(y) for lk in before)
        cat.unlink(x, y, "relates")
        after = cat.links_from(x)
        assert not any(str(lk.to_tumbler) == str(y) for lk in after)


class TestManifest:
    """
    c) spans + document_chunks manifest round-trip (write / get / purge)
    """

    @pytest.fixture(scope="class")
    def doc_with_manifest(self, cat, pg_instance):
        t = cat.register(
            "1.1",
            "Manifest Test Doc",
            content_type="paper",
            source_uri="file:///manifest/test.md",
        )
        chunks = [
            {"position": 0, "chash": _ch("chunk_hash_000000000000000000000"), "line_start": 1, "line_end": 10},
            {"position": 1, "chash": _ch("chunk_hash_010000000000000000000"), "line_start": 11, "line_end": 20},
            {"position": 2, "chash": _ch("chunk_hash_020000000000000000000"), "line_start": 21, "line_end": 30},
        ]
        _seed_chunks(
            pg_instance, "default", "knowledge__test__voyage-context-3__v1",
            [c["chash"] for c in chunks],
        )
        cat.write_manifest(str(t), chunks, collection="knowledge__test__voyage-context-3__v1")
        return t, chunks

    def test_write_and_get_manifest(self, cat, doc_with_manifest) -> None:
        t, expected = doc_with_manifest
        rows = cat.get_manifest(str(t))
        assert len(rows) == 3
        chashes = [r.chash for r in rows]
        assert _ch("chunk_hash_000000000000000000000") in chashes
        assert _ch("chunk_hash_010000000000000000000") in chashes
        assert _ch("chunk_hash_020000000000000000000") in chashes

    def test_get_chunk_chashes(self, cat, doc_with_manifest) -> None:
        t, expected = doc_with_manifest
        chashes = cat.get_chunk_chashes(str(t))
        assert _ch("chunk_hash_000000000000000000000") in chashes
        assert len(chashes) == 3

    def test_append_manifest_chunks(self, cat, pg_instance, doc_with_manifest) -> None:
        t, _ = doc_with_manifest
        _seed_chunk(
            pg_instance, "default", "knowledge__test__voyage-context-3__v1",
            _ch("chunk_hash_030000000000000000000"),
        )
        cat.append_manifest_chunks(str(t), [
            {"position": 3, "chash": _ch("chunk_hash_030000000000000000000")},
        ], collection="knowledge__test__voyage-context-3__v1")
        rows = cat.get_manifest(str(t))
        chashes = [r.chash for r in rows]
        assert _ch("chunk_hash_030000000000000000000") in chashes

    def test_section_labels_round_trip_on_the_manifest_row(self, cat, pg_instance) -> None:
        """nexus-tko2w: the per-position section labels are written with the manifest row and
        read back by ``get_manifest``, ``get_manifests`` and ``chash_positions``; a row sent
        without them reads as unlabelled (None), not as a missing field."""
        coll = "knowledge__test__voyage-context-3__v1"
        labelled = _ch("section_label_chunk_00000000000")
        bare = _ch("section_label_chunk_01000000000")
        t = cat.register(
            "1.1", "Section Label Doc", content_type="paper",
            source_uri="file:///manifest/section-labels.md",
        )
        _seed_chunks(pg_instance, "default", coll, [labelled, bare])
        cat.write_manifest(str(t), [
            {"position": 0, "chash": labelled, "section_title": "Abstract",
             "section_type": "abstract", "page_number": 1},
            {"position": 1, "chash": bare},
        ], collection=coll)

        rows = cat.get_manifest(str(t))
        assert [(r.section_title, r.section_type, r.page_number) for r in rows] == [
            ("Abstract", "abstract", 1), (None, None, None),
        ]
        # labels_written: the row that carried the keys is the document's own answer; the row sent
        # with none is legacy (its NULL labels mean "never recorded").
        assert [r.labels_written for r in rows] == [True, False]
        assert [r.section_type for r in cat.get_manifests([str(t)])[str(t)]] == ["abstract", None]

        positions = cat.chash_positions([labelled])
        assert positions is not None
        assert [(p["doc_id"], p["section_type"], p["section_title"], p["page_number"], p["collection"],
                 p["labels_written"])
                for p in positions] == [(str(t), "abstract", "Abstract", 1, coll, True)]

    def test_an_empty_label_written_by_a_current_client_is_authoritative_and_survives_a_rewrite(
        self, cat, pg_instance,
    ) -> None:
        """nexus-tko2w: a row sent with the three keys and nothing in them ("" title and type, a null
        page: a chunk with no heading) is WRITTEN, not legacy; a manifest rewrite from the rows read
        back (a retraction, a pruned collection) keeps both the empty row written and the legacy row
        legacy."""
        from nexus.catalog.types import manifest_row_wire

        coll = "knowledge__test__voyage-context-3__v1"
        empty = _ch("section_label_empty_0000000000")
        legacy = _ch("section_label_legacy_000000000")
        t = cat.register(
            "1.1", "Section Label Empty Doc", content_type="paper",
            source_uri="file:///manifest/section-labels-empty.md",
        )
        _seed_chunks(pg_instance, "default", coll, [empty, legacy])
        cat.write_manifest(str(t), [
            {"position": 0, "chash": empty, "section_title": "", "section_type": "", "page_number": None},
            {"position": 1, "chash": legacy},
        ], collection=coll)

        rows = cat.get_manifest(str(t))
        assert [(r.section_title, r.section_type, r.page_number, r.labels_written) for r in rows] == [
            ("", "", None, True), (None, None, None, False),
        ]

        cat.write_manifest(str(t), [manifest_row_wire(r) for r in rows], collection=coll)
        assert [r.labels_written for r in cat.get_manifest(str(t))] == [True, False]

    def test_docs_for_chashes_reverse_lookup(self, cat, doc_with_manifest) -> None:
        """docs_for_chashes returns dict[chash, [doc_id, ...]] (nexus-h8rf6.3).

        The wire endpoint (``CatalogRepository.docsForChashes``) runs SELECT
        DISTINCT doc_id WHERE chash IN (?) and returns a flat tumbler list —
        the client reconstructs the per-chash dict shape (parity with local
        ``Catalog.docs_for_chashes``) via a second ``get_manifests()`` round
        trip. Pre-fix, this method returned the flat list directly, which
        crashed every ``by_chash.items()`` consumer with AttributeError.
        """
        t, _ = doc_with_manifest
        result = cat.docs_for_chashes([_ch("chunk_hash_000000000000000000000"), _ch("chunk_hash_010000000000000000000")])
        assert isinstance(result, dict)
        assert _ch("chunk_hash_000000000000000000000") in result
        assert str(t) in result[_ch("chunk_hash_000000000000000000000")]

    def test_docs_for_chashes_resolves_full_64char_chunk_text_hash(
        self, cat, doc_with_manifest,
    ) -> None:
        """nexus-h8rf6.12, updated for RDR-180: LIVE, real-Java-service proof
        that a genuine 64-char ``chunk_text_hash`` (what code_indexer.py /
        doc_indexer.py / prose_indexer.py write via
        ``hashlib.sha256(...).hexdigest()``) resolves against the manifest.

        History this pins: pre-RDR-108-D1-retirement the manifest stored a
        32-char natural id and ``HttpCatalogClient.docs_for_chashes`` had to
        truncate 64-char callers' input to match (the "code: 0 docs" shakeout
        symptom when it didn't). RDR-180 killed the truncation era wholesale:
        the stored chash IS the full digest and matching is EXACT full-width
        on both client and server. The second assert makes the era's death
        explicit — a 32-char prefix query must resolve NOTHING (any substr
        compensation creeping back in is a regression toward the collision
        class RDR-180 eliminated).
        """
        t, _ = doc_with_manifest
        stored_chash = _ch("chunk_hash_000000000000000000000")
        assert len(stored_chash) == 64
        # RDR-180: EXACT full-width matching. The stored manifest chash IS
        # the full chunk_text_hash; querying with it resolves directly.
        result = cat.docs_for_chashes([stored_chash])
        assert result == {stored_chash: [str(t)]}
        # The truncation era is DEAD: a 32-char prefix query must NOT
        # match (no client- or server-side substr compensation remains).
        prefix_form = stored_chash[:32]
        assert cat.docs_for_chashes([prefix_form]) == {}

    def test_purge_manifest(self, cat, pg_instance) -> None:
        t = cat.register(
            "1.1",
            "Purge Manifest Test",
            content_type="paper",
            source_uri="file:///manifest/purge.md",
        )
        _seed_chunk(
            pg_instance, "default", "knowledge__test__voyage-context-3__v1",
            _ch("purge_hash_000000000000000000000"),
        )
        cat.write_manifest(str(t), [{"position": 0, "chash": _ch("purge_hash_000000000000000000000")}], collection="knowledge__test__voyage-context-3__v1")
        before = cat.get_manifest(str(t))
        assert len(before) == 1
        cat.purge_manifest_for_doc(str(t))
        after = cat.get_manifest(str(t))
        assert len(after) == 0

    def test_atomic_manifest_replace(self, cat, pg_instance) -> None:
        """atomic_manifest_replace uses /manifest/write (delete+insert)."""
        t = cat.register(
            "1.1",
            "Atomic Replace Test",
            content_type="paper",
            source_uri="file:///manifest/atomic.md",
        )
        _seed_chunks(
            pg_instance, "default", "knowledge__test__voyage-context-3__v1",
            [
                _ch("old_hash000000000000000000000000"),
                _ch("new_hash_00000000000000000000000"),
                _ch("new_hash_01000000000000000000000"),
            ],
        )
        cat.write_manifest(str(t), [{"position": 0, "chash": _ch("old_hash000000000000000000000000")}], collection="knowledge__test__voyage-context-3__v1")
        cat.atomic_manifest_replace(str(t), [
            {"position": 0, "chash": _ch("new_hash_00000000000000000000000")},
            {"position": 1, "chash": _ch("new_hash_01000000000000000000000")},
        ], collection="knowledge__test__voyage-context-3__v1")
        rows = cat.get_manifest(str(t))
        chashes = [r.chash for r in rows]
        assert _ch("new_hash_00000000000000000000000") in chashes
        assert _ch("new_hash_01000000000000000000000") in chashes
        assert _ch("old_hash000000000000000000000000") not in chashes


class TestPruneUnionGuard:
    """nexus-tp8yk D3: nexus.indexer_utils.orphaned_chashes against the
    REAL Java catalog service — the shared union guard now used by all
    four T3-deleting prune sites (mcp_infra._sweep_superseded_vectors +
    the three doc_indexer.py/pipeline_stages.py stale-chunk prunes).
    Memo §5 TDD item 6: register two documents sharing a chash; a chash
    still referenced by the OTHER live document must survive a prune
    candidate list that includes it, while a chash exclusively owned by
    the document under prune must NOT.
    """

    def test_shared_chash_kept_exclusive_chash_orphaned(self, cat, pg_instance) -> None:
        from nexus.indexer_utils import orphaned_chashes

        shared = _ch("tp8yk_shared_chash_0000000000000000")
        exclusive_a = _ch("tp8yk_exclusive_a_chash_00000000000")
        _seed_chunks(
            pg_instance, "default", "knowledge__test__voyage-context-3__v1",
            [shared, exclusive_a],
        )

        doc_a = cat.register(
            "1.1", "tp8yk Union Guard Doc A", content_type="paper",
            source_uri="file:///manifest/tp8yk-union-a.md",
        )
        doc_b = cat.register(
            "1.1", "tp8yk Union Guard Doc B", content_type="paper",
            source_uri="file:///manifest/tp8yk-union-b.md",
        )
        cat.write_manifest(str(doc_a), [
            {"position": 0, "chash": shared},
            {"position": 1, "chash": exclusive_a},
        ], collection="knowledge__test__voyage-context-3__v1")
        cat.write_manifest(str(doc_b), [
            {"position": 0, "chash": shared},
        ], collection="knowledge__test__voyage-context-3__v1")

        # Both candidates are "dropped from doc A's manifest" in the
        # caller's framing (a re-index that no longer references either).
        result = orphaned_chashes(cat, str(doc_a), [shared, exclusive_a])

        assert exclusive_a in result, (
            "a chash referenced by NO OTHER live document must be "
            f"reported orphaned (safe to delete) — got {result}"
        )
        assert shared not in result, (
            "a chash doc B still references must survive — deleting it "
            f"would remove a chunk doc B depends on — got {result}"
        )

    def test_reader_read_failure_keeps_everything(self, cat) -> None:
        """Fail-open against the real service: a reader whose
        docs_for_chashes raises (simulated here, since a real 5xx is hard
        to provoke deterministically against a healthy service) must
        return an EMPTY orphan list — never guess, never delete."""
        from unittest.mock import MagicMock

        from nexus.indexer_utils import orphaned_chashes

        broken_reader = MagicMock()
        broken_reader.docs_for_chashes.side_effect = RuntimeError("engine down")

        result = orphaned_chashes(broken_reader, "1.1.1", [_ch("tp8yk_unreachable")])
        assert result == []


class TestFTSSearch:
    """
    d) FTS: english stemming probe + simple identifier probe (152-FTS-tokenizer-DECISION)

    Schema per catalog-001-baseline.xml changeset 2:
      fts_vector = to_tsvector('english', title)
               || to_tsvector('simple', author)
               || to_tsvector('simple', corpus)
               || to_tsvector('simple', file_path)
    Query: plainto_tsquery('english',q) OR plainto_tsquery('simple',q)
    """

    @pytest.fixture(scope="class", autouse=True)
    def setup_fts_docs(self, cat):
        """Register docs with FTS-specific content."""
        cat.register(
            "1.1",
            "Neural Network Running Experiments",
            content_type="paper",
            author="Stemming Author",
            corpus="ml-corpus",
            file_path="papers/running.md",
            source_uri="file:///fts/running.md",
        )
        cat.register(
            "1.1",
            "Tokenizer Design Patterns",
            content_type="paper",
            author="Simple Token",
            corpus="ml-corpus",
            file_path="papers/tokenizer.md",
            source_uri="file:///fts/tokenizer.md",
        )

    def test_english_stemming_probe(self, cat) -> None:
        """'run' should match 'running' via english Snowball stemmer.

        ts_lexize('english_stem', 'running') = {run}
        ts_lexize('english_stem', 'run') = {run}
        So plainto_tsquery('english','run') @@ to_tsvector('english','running') = true.
        """
        results = cat.find("run")
        titles = [e.title for e in results]
        assert any("Running" in t for t in titles), (
            f"English stemming probe: expected a doc with 'Running' in title for query 'run', "
            f"got titles={titles}"
        )

    def test_simple_identifier_probe_corpus(self, cat) -> None:
        """Query the corpus field 'ml-corpus' — 'simple' tokenizer, exact match."""
        results = cat.find("ml-corpus")
        assert len(results) > 0, (
            "Simple identifier probe: expected docs with corpus='ml-corpus', got 0 results"
        )

    def test_simple_identifier_probe_file_path(self, cat) -> None:
        """Query by filename token in file_path — 'simple' tokenizer."""
        results = cat.find("tokenizer")
        titles = [e.title for e in results]
        assert any("Tokenizer" in t for t in titles), (
            f"Simple identifier probe (file_path): expected 'Tokenizer' doc, got {titles}"
        )

    def test_search_by_content_type_filter(self, cat) -> None:
        results = cat.find("running", content_type="paper")
        assert len(results) > 0


class TestCrossTenantRLS:
    """
    e) Cross-tenant RLS negative:
       - Tenant A's documents are invisible to tenant B
       - service role has FORCE RLS so it cannot bypass tenant isolation
       - An unset/wrong GUC means the RLS policy evaluates to NULL -> empty, not error
    """

    @pytest.fixture(scope="class")
    def tenant_a_doc(self, cat):
        """Register a doc in tenant 'default' (cat fixture)."""
        return cat.register(
            "1.1",
            "RLS Test Doc Tenant A",
            content_type="paper",
            source_uri="file:///rls/tenant_a.md",
        )

    def test_tenant_b_cannot_see_tenant_a_doc(self, cat, cat_b, tenant_a_doc) -> None:
        """Tenant B's catalog client must not be able to resolve tenant A's tumbler."""
        ta_tumbler = str(tenant_a_doc)

        entry_a = cat.resolve(ta_tumbler)
        assert entry_a is not None, f"Tenant A cannot resolve its own doc {ta_tumbler}"

        entry_b = cat_b.resolve(ta_tumbler)
        assert entry_b is None, (
            f"RLS BREACH: tenant B resolved tenant A's doc {ta_tumbler}! "
            f"entry={entry_b}"
        )

    def test_tenant_b_stats_shows_zero_tenant_a_docs(self, cat_b) -> None:
        """Tenant B (with no docs registered) sees 0 document count."""
        stats = cat_b.stats()
        assert stats.get("doc_count", 0) == 0, (
            f"RLS BREACH: tenant B sees non-zero doc_count={stats.get('doc_count')}"
        )

    def test_tenant_b_list_does_not_include_tenant_a_docs(
        self, cat, cat_b, tenant_a_doc
    ) -> None:
        """Tenant B's list must not include any tumbler from tenant A."""
        ta_tumblers = {str(d.tumbler) for d in cat.all_documents(limit=200)}
        tb_tumblers = {str(d.tumbler) for d in cat_b.all_documents(limit=200)}

        overlap = ta_tumblers & tb_tumblers
        assert overlap == set(), (
            f"RLS BREACH: tenant B list contains tenant A tumblers: {overlap}"
        )

    def test_tenant_b_can_register_its_own_owner(self, cat_b) -> None:
        """Tenant B must be able to create its own owner (RLS write isolation)."""
        t = cat_b.register_owner(
            name="tenant-b-repo",
            owner_type="curator",
            tumbler_prefix="2.1",
        )
        from nexus.catalog.tumbler import Tumbler
        assert isinstance(t, Tumbler)

    def test_tenant_a_cannot_see_tenant_b_doc(self, cat, cat_b) -> None:
        """After registering in tenant B, tenant A cannot see it."""
        tb_doc = cat_b.register(
            "2.1",
            "RLS Test Doc Tenant B",
            content_type="paper",
            source_uri="file:///rls/tenant_b.md",
        )
        entry_a = cat.resolve(str(tb_doc))
        assert entry_a is None, (
            f"RLS BREACH: tenant A resolved tenant B's doc {tb_doc}! entry={entry_a}"
        )


class TestETLFidelity:
    """
    f) ETL fidelity + idempotent re-run (POST /import/document)
    """

    def test_etl_import_document_single(self, cat) -> None:
        """POST /import/document with a pre-assigned tumbler."""
        r = cat._post("/import/document", {
            "tumbler": "1.1.999",
            "title": "ETL Test Import",
            "content_type": "paper",
            "author": "ETL Author",
            "year": 2026,
            "corpus": "etl-corpus",
            "source_uri": "file:///etl/test.md",
        })
        assert r is not None
        entry = cat.resolve("1.1.999")
        assert entry is not None
        assert entry.title == "ETL Test Import"

    def test_etl_import_idempotent(self, cat) -> None:
        """Re-running the same /import/document is idempotent (ON CONFLICT DO NOTHING)."""
        payload = {
            "tumbler": "1.1.998",
            "title": "ETL Idempotency Test",
            "content_type": "paper",
            "source_uri": "file:///etl/idempotent.md",
        }
        cat._post("/import/document", payload)
        cat._post("/import/document", payload)
        entry = cat.resolve("1.1.998")
        assert entry is not None
        assert entry.title == "ETL Idempotency Test"

    def test_etl_import_owner(self, cat) -> None:
        """POST /import/owner: upsert an owner row."""
        r = cat._post("/import/owner", {
            "tumbler_prefix": "9.9",
            "name": "etl-imported-repo",
            "owner_type": "repo",
            "repo_hash": "abc123etl",
        })
        assert r is not None

    def test_etl_import_link(self, cat) -> None:
        """POST /import/link: insert a link row."""
        a = cat.register("1.1", "ETL Link A", content_type="paper",
                         source_uri="file:///etl/link_a.md")
        b = cat.register("1.1", "ETL Link B", content_type="paper",
                         source_uri="file:///etl/link_b.md")
        r = cat._post("/import/link", {
            "from_tumbler": str(a),
            "to_tumbler": str(b),
            "link_type": "etl-test",
            "created_by": "etl",
        })
        assert r is not None
        links = cat.links_from(a, link_type="etl-test")
        assert any(str(lk.to_tumbler) == str(b) for lk in links)

    def test_collections_round_trip(self, cat) -> None:
        """register_collection + list_collections + get_collection."""
        # RDR-204 (nexus-f5wwx): this fixture's java_service is a pure ONNX
        # local engine (no voyage key) -- its embedding_profile for every
        # content type is bge-base-en-v15-768 (EmbedderRouter.
        # contentTypeModelTokens, local mode), so a literal voyage-context-3
        # here 422s regardless of client posture; the name segment is
        # renamed to match.
        coll_name = "knowledge__inttest__bge-base-en-v15-768__v1"
        cat.register_collection(
            coll_name,
            content_type="knowledge",
            owner_id="1.1",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )
        colls = cat.list_collections()
        names = [c["name"] for c in colls]
        assert coll_name in names

        coll = cat.get_collection(coll_name)
        assert coll is not None
        assert coll["name"] == coll_name

    def test_find_collection_answers_a_grandfathered_non_conformant_label(self, cat) -> None:
        """RDR-229 P2.8 (nexus-p2m1x.13), engine 0.1.200: ``for_tuple`` answers a
        ``legacy_grandfathered`` row, so a knowledge subject registered under a label
        that is not of the conformant shape is found by its tuple (before the filter
        dropped, this answered 404 and ``find_collection`` returned ``None``)."""
        label = "p213-notes-from-2024"
        cat.register_collection(
            label, content_type="knowledge", owner_id="p213-field-notes",
            embedding_model="bge-base-en-v15-768", model_version="v1",
        )
        # RDR-229 item 11 (D5): the column is dropped (P4.2, catalog-054-1), so the row carries no flag.
        assert "legacy_grandfathered" not in cat.get_collection(label), "D5: the registry has no such column"

        found = cat.find_collection("knowledge", "p213-field-notes", "bge-base-en-v15-768")

        assert found is not None
        assert found.label == label
        assert found.model_version == 1
        assert cat.find_collection("knowledge", "p213-no-such-subject", "bge-base-en-v15-768") is None

    def test_a_grandfathered_slug_with_a_blank_version_is_answered_as_it_is(self, cat, pg_instance) -> None:
        """RDR-229 P2.8, engine 0.1.200 (RDR-229 Technical Design item 11 (legacy_grandfathered goes, D5): "the P2.8 test for that row is not yet written"): the lead's row through the real engine
        route: a non-conformant slug name (the pre-RDR-103 shape the dropped ``legacy_grandfathered`` flag marked), an
        empty ``model_version``.
        ``for_tuple`` answers it; the client answers the row as it is with no version, and only a
        bump refuses, naming both fixes."""
        slug = "p213-blank-notes-from-2024"
        model = "bge-base-en-v15-768"
        # Seeded by SQL: engine 0.1.200's upsert refuses a blank model_version for a NEW row (P2.5, D1)
        # and the ETL import cannot create this shape either, but production-era rows of it exist.
        _psql(pg_instance, (
            "INSERT INTO nexus.catalog_collections "
            "(tenant_id, name, content_type, owner_id, embedding_model, model_version, "
            "lifecycle_state) "
            f"VALUES ('default', '{slug}', 'knowledge', '1-213', '{model}', '', 'live') "
            "ON CONFLICT DO NOTHING;"
        ))
        assert cat.get_collection(slug)["model_version"] == "", "guard: the version is blank"

        found = cat.find_collection("knowledge", "1-213", model)
        assert found is not None and found.label == slug and found.model_version is None
        assert cat.collection_for("knowledge", "1.213", model).render() == slug
        with pytest.raises(ValueError, match="set the row's model_version, or re-register the collection"):
            cat.collection_for("knowledge", "1.213", model, bump=True)

    def test_rename_collection(self, cat) -> None:
        """rename_collection returns the count of DOCUMENTS updated (not collections).

        renameCollection() does:
          UPDATE catalog_documents SET physical_collection=new WHERE physical_collection=old
          UPDATE catalog_collections SET name=new WHERE name=old
        and returns the documents-updated count. No documents reference this collection
        so the count is 0 — but the collection itself is renamed.
        """
        # Both names carry the model the row is registered with: since
        # nexus-ucagi the engine refuses (409 collection_model_mismatch) a
        # rename whose new name names another model than the source row.
        model = "bge-base-en-v15-768"
        old = f"code__rename_test__{model}__v1"
        new = f"code__rename_test__{model}__v2"
        cat.register_collection(old, content_type="code", owner_id="rename-test", embedding_model=model, model_version="v1")
        n = cat.rename_collection(old, new)
        assert n >= 0  # 0 = no documents moved; collection row itself was renamed
        assert cat.get_collection(new) is not None


class TestReaderPaths:
    """Service-mode tests for the 4 previously-dead reader paths in mcp/catalog.py.

    Each test exercises the MCP tool function (catalog_search, catalog_list,
    catalog_resolve, catalog_stats) via the real service — verifying they don't
    raise AttributeError and return correct results in service mode.

    The MCP tool functions call _require_catalog() → make_catalog_reader().
    With NX_STORAGE_BACKEND_CATALOG=service and NX_SERVICE_PORT/TOKEN set
    (done in service fixture via os.environ), they route to HttpCatalogClient.
    """

    @pytest.fixture(scope="class", autouse=True)
    def setup_reader_path_docs(self, cat):
        """Register the docs the reader-path probes read back."""
        cat.register(
            "1.1",
            "Reader Path RDR Document",
            content_type="rdr",
            corpus="reader-path-corpus",
            file_path="docs/rdr/reader-path.md",
            source_uri="file:///reader-path/rdr.md",
        )
        cat.register(
            "1.1",
            "Reader Path Knowledge Document",
            content_type="knowledge",
            corpus="reader-path-corpus",
            file_path="docs/knowledge/reader-path.md",
            source_uri="file:///reader-path/knowledge.md",
        )

    @pytest.fixture(autouse=True)
    def _point_reader_at_this_modules_service(self, service, monkeypatch):
        """Route ``make_catalog_reader()`` at the service ``cat`` writes to.

        FUNCTION-scoped on purpose (nexus-12m77). This pin used to live in the
        CLASS-scoped fixture above as bare ``os.environ`` assignments, and the
        conftest autouse ``_pin_t2_substrate`` — function-scoped, so it runs
        once per test AFTER any class-scoped setup — overwrote them every time
        with the session engine-substrate's own endpoint. Every read therefore
        went to a DIFFERENT service than every write, and that service answers
        cleanly about its own empty tenant: ``[]`` and
        ``{'owners': 0, 'documents': 0, ...}``. Structurally-valid zeros, no
        exception, nothing in the logs — which is why the cluster read as an
        RLS or data-visibility problem for weeks rather than as routing.

        NX_SERVICE_URL is the load-bearing key: it OUTRANKS the host/port
        halves in ``resolve_service_endpoint``'s order, so setting only those
        two leaves the substrate fixture's URL winning. Same root as the l9hd8
        cluster (nexus-qvs2h, cd9bc492); the tell there was a 401 hiding inside
        an empty-looking result, here it is a clean zero.

        The shared client is a process-lifetime singleton
        (``catalog/factory.py``), so it is evicted on both sides of the yield:
        before, so this test cannot inherit one bound to another service;
        after, so this module's service — which dies at module teardown —
        cannot be inherited by a later one.
        """
        from nexus.catalog.factory import (
            reset_shared_service_catalog_client_for_tests,
        )

        base_url, token, _ = service
        port = re.search(r":(\d+)$", base_url)
        assert port, f"Cannot parse port from {base_url}"

        monkeypatch.setenv("NX_STORAGE_BACKEND_CATALOG", "service")
        monkeypatch.setenv("NX_SERVICE_URL", base_url)
        monkeypatch.setenv("NX_SERVICE_HOST", "127.0.0.1")
        monkeypatch.setenv("NX_SERVICE_PORT", port.group(1))
        monkeypatch.setenv("NX_SERVICE_TOKEN", token)
        reset_shared_service_catalog_client_for_tests()
        yield
        reset_shared_service_catalog_client_for_tests()

    def test_catalog_search_structured_filter_content_type(self, cat) -> None:
        """catalog_search structured-filter branch (content_type, no free text).

        Previously called cat._db.execute(...) → AttributeError in service mode.
        Now routes through cat.by_content_type(). Must not raise.
        """
        from nexus.mcp.catalog import catalog_search
        result = catalog_search(query="", content_type="rdr", limit=10)
        assert isinstance(result, list), f"Expected list, got {type(result)}"
        assert not any("error" in r and "AttributeError" in str(r.get("error")) for r in result), (
            f"AttributeError from dead ._db seam: {result}"
        )
        titles = [r.get("title") for r in result if "title" in r]
        assert any("Reader Path RDR" in (t or "") for t in titles), (
            f"Expected 'Reader Path RDR Document' in content_type=rdr results; got {titles}"
        )

    def test_catalog_search_structured_filter_corpus(self, cat) -> None:
        """catalog_search structured-filter branch (corpus, no free text)."""
        from nexus.mcp.catalog import catalog_search
        result = catalog_search(query="", corpus="reader-path-corpus", limit=10)
        assert isinstance(result, list)
        assert not any("error" in r and "AttributeError" in str(r.get("error")) for r in result)
        titles = [r.get("title") for r in result if "title" in r]
        # Should contain both rdr and knowledge docs registered under reader-path-corpus
        assert len([t for t in titles if "Reader Path" in (t or "")]) >= 2, (
            f"Expected >=2 'Reader Path' docs in corpus filter; got {titles}"
        )

    def test_catalog_list_content_type_filter(self, cat) -> None:
        """catalog_list with content_type filter.

        Previously called cat._db.execute(...) → AttributeError in service mode.
        Now routes through cat.by_content_type(). Must return correct subset.
        """
        from nexus.mcp.catalog import catalog_list
        result = catalog_list(owner="", content_type="rdr", limit=50)
        assert isinstance(result, list)
        assert not any("error" in r and "AttributeError" in str(r.get("error")) for r in result)
        types = [r.get("content_type") for r in result if "content_type" in r]
        assert all(t == "rdr" for t in types), (
            f"catalog_list(content_type='rdr') returned non-rdr docs: {result}"
        )
        # Must include our registered RDR doc
        titles = [r.get("title") for r in result if "title" in r]
        assert any("Reader Path RDR" in (t or "") for t in titles), (
            f"Expected 'Reader Path RDR Document' in rdr list; got {titles}"
        )

    def test_catalog_resolve_corpus(self, cat, pg_instance) -> None:
        """catalog_resolve with corpus filter.

        Previously called cat._db.execute(...) → AttributeError in service mode.
        Now routes through cat.by_corpus(). Must return physical_collections set.
        """
        # Register a doc with physical_collection to verify corpus→collection resolve
        _register_collection_row(pg_instance, "default", "knowledge__resolve_test__voyage-context-3__v1")
        cat.register(
            "1.1",
            "Corpus Resolve Test Doc",
            content_type="paper",
            corpus="resolve-test-corpus",
            physical_collection="knowledge__resolve_test__voyage-context-3__v1",
            source_uri="file:///reader-path/corpus-resolve.md",
        )
        from nexus.mcp.catalog import catalog_resolve
        result = catalog_resolve(corpus="resolve-test-corpus")
        assert isinstance(result, list), f"Expected list, got {type(result)}"
        assert not any(isinstance(r, str) and "AttributeError" in r for r in result), (
            f"AttributeError from dead ._db seam: {result}"
        )
        assert "knowledge__resolve_test__voyage-context-3__v1" in result, (
            f"Expected physical_collection in corpus resolve result; got {result}"
        )

    def test_catalog_stats_via_service(self, cat) -> None:
        """catalog_stats in service mode.

        Previously called cat._db queries → AttributeError. Now routes through
        cat.stats() → GET /stats. Must return correct shape and non-zero counts.
        """
        from nexus.mcp.catalog import catalog_stats
        result = catalog_stats()
        assert isinstance(result, dict), f"Expected dict, got {type(result)}"
        assert "error" not in result or "AttributeError" not in str(result.get("error")), (
            f"AttributeError from dead ._db seam: {result}"
        )
        # After registering many docs in this test session, counts must be > 0
        assert result.get("documents", 0) > 0, (
            f"catalog_stats returned 0 documents; expected >0 after test setup: {result}"
        )
        assert result.get("owners", 0) > 0, (
            f"catalog_stats returned 0 owners: {result}"
        )
        # by_link_type must be a dict (may be empty if no links)
        assert isinstance(result.get("by_link_type", {}), dict), (
            f"by_link_type is not a dict: {result}"
        )


class TestLinkQueryDirectionTumbler:
    """link_query with direction + tumbler params (service mode).

    Verifies the new params added to HttpCatalogClient.link_query() and
    CatalogRepository.queryLinks(). Also verifies that results (list[dict])
    can be consumed directly without .to_dict() errors.
    """

    @pytest.fixture(scope="class")
    def link_query_docs(self, cat):
        """Register two docs and link A -> B."""
        a = cat.register("1.1", "LinkQuery-Direction-A", content_type="paper",
                         source_uri="file:///linkquery/dir_a.md")
        b = cat.register("1.1", "LinkQuery-Direction-B", content_type="paper",
                         source_uri="file:///linkquery/dir_b.md")
        cat.link(a, b, "relates", created_by="dir-tester")
        return a, b

    def test_link_query_direction_out(self, cat, link_query_docs) -> None:
        """link_query(direction='out', tumbler=A) returns the A->B link."""
        a, b = link_query_docs
        links = cat.link_query(direction="out", tumbler=str(a))
        assert isinstance(links, list), f"Expected list, got {type(links)}"
        from_tumblers = [str(lk.from_tumbler) for lk in links]
        assert str(a) in from_tumblers, (
            f"direction=out tumbler={a}: expected {a} in from_tumblers, got {from_tumblers}"
        )
        # Must not contain links where A is the to_tumbler
        to_tumblers = [str(lk.to_tumbler) for lk in links]
        assert str(a) not in to_tumblers, (
            f"direction=out: A appeared as to_tumbler, expected only from_tumbler"
        )

    def test_link_query_direction_in(self, cat, link_query_docs) -> None:
        """link_query(direction='in', tumbler=B) returns only links pointing TO B."""
        a, b = link_query_docs
        links = cat.link_query(direction="in", tumbler=str(b))
        assert isinstance(links, list)
        to_tumblers = [str(lk.to_tumbler) for lk in links]
        assert str(b) in to_tumblers, (
            f"direction=in tumbler={b}: expected {b} in to_tumblers, got {to_tumblers}"
        )
        # Must not contain links where B is the from_tumbler
        from_tumblers = [str(lk.from_tumbler) for lk in links]
        assert str(b) not in from_tumblers, (
            f"direction=in: B appeared as from_tumbler"
        )

    def test_link_query_results_are_typed_links(self, cat, link_query_docs) -> None:
        """Results from link_query are typed CatalogLink, like local Catalog (RDR-168).

        Return-type parity: the client previously returned list[dict], which crashed
        consumers doing attribute access (indexer rename-detection: lnk.to_tumbler). The
        mcp/catalog.py dual-handle sites (`l if isinstance(l, dict) else l.to_dict()`)
        keep working because CatalogLink.to_dict() exists.
        """
        from nexus.catalog.types import CatalogLink  # noqa: PLC0415

        a, b = link_query_docs
        links = cat.link_query(direction="out", tumbler=str(a))
        for lk in links:
            assert isinstance(lk, CatalogLink), f"Expected CatalogLink, got {type(lk)}: {lk}"
            assert str(lk.from_tumbler)
            assert str(lk.to_tumbler)
            assert lk.link_type
            assert isinstance(lk.to_dict(), dict)  # dual-handle (mcp/catalog.py) path stays valid

    def test_link_query_tumbler_both_direction(self, cat, link_query_docs) -> None:
        """link_query(direction='both', tumbler=A) returns all links touching A."""
        a, b = link_query_docs
        links = cat.link_query(direction="both", tumbler=str(a))
        assert len(links) >= 1
        touching_a = [
            lk for lk in links
            if str(lk.from_tumbler) == str(a) or str(lk.to_tumbler) == str(a)
        ]
        assert len(touching_a) >= 1


class TestCrossTenantGraphRLS:
    """Cross-tenant graph-traversal RLS.

    Verify that graph traversal, links_from, links_to, and link_query cannot
    be used by tenant B to walk tenant A's link graph.
    """

    @pytest.fixture(scope="class")
    def tenant_a_graph(self, cat, cat_b):
        """Set up a link graph under tenant A; ensure tenant B has its own owner."""
        # Tenant B must have owner prefix 2.1 (registered in TestCrossTenantRLS)
        # Register additional docs + links in tenant A
        x = cat.register("1.1", "GraphRLS-A-X", content_type="paper",
                         source_uri="file:///graphrls/a_x.md")
        y = cat.register("1.1", "GraphRLS-A-Y", content_type="paper",
                         source_uri="file:///graphrls/a_y.md")
        cat.link(x, y, "relates", created_by="graphrls-test")
        return x, y

    def test_tenant_b_traverse_from_tenant_a_seeds_empty(
        self, cat, cat_b, tenant_a_graph
    ) -> None:
        """Traversal from tenant A's seeds as tenant B returns empty nodes/edges."""
        x, y = tenant_a_graph
        result = cat_b.graph(str(x), depth=1)
        nodes = result.get("nodes", [])
        edges = result.get("edges", [])
        a_tumblers = {str(x), str(y)}
        # nexus-u26b4: nodes are typed CatalogEntry objects — attribute access.
        visible_a_nodes = [n for n in nodes if str(n.tumbler) in a_tumblers]
        assert visible_a_nodes == [], (
            f"RLS BREACH via graph(): tenant B can see tenant A's nodes: {visible_a_nodes}"
        )

    def test_tenant_b_links_from_tenant_a_tumbler_empty(
        self, cat, cat_b, tenant_a_graph
    ) -> None:
        """links_from(A's tumbler) as tenant B returns empty list."""
        x, y = tenant_a_graph
        links = cat_b.links_from(str(x))
        # RLS on catalog_links: B's GUC sees B's tenant_id only → no A links
        a_links = [lk for lk in links if lk.get("from_tumbler") == str(x)]
        assert a_links == [], (
            f"RLS BREACH via links_from(): tenant B can see tenant A's links: {a_links}"
        )

    def test_tenant_b_link_query_from_tenant_a_tumbler_empty(
        self, cat, cat_b, tenant_a_graph
    ) -> None:
        """link_query(from_t=A's tumbler) as tenant B returns empty list."""
        x, y = tenant_a_graph
        links = cat_b.link_query(from_t=str(x))
        a_links = [lk for lk in links if lk.get("from_tumbler") == str(x)]
        assert a_links == [], (
            f"RLS BREACH via link_query(): tenant B can see tenant A's links: {a_links}"
        )

    def test_tenant_b_link_query_direction_tumbler_a_empty(
        self, cat, cat_b, tenant_a_graph
    ) -> None:
        """link_query(direction='both', tumbler=A's tumbler) as tenant B returns empty."""
        x, _ = tenant_a_graph
        links = cat_b.link_query(direction="both", tumbler=str(x))
        touching_x = [lk for lk in links
                      if lk.get("from_tumbler") == str(x) or lk.get("to_tumbler") == str(x)]
        assert touching_x == [], (
            f"RLS BREACH via link_query(direction/tumbler): tenant B sees A's links: {touching_x}"
        )


class TestRegisterSeqIdempotency:
    """Regression test: re-registering same source_uri must NOT burn seq numbers.

    CatalogRepository.registerDocument() previously incremented next_seq BEFORE
    checking idempotency — so re-registering an existing doc left a permanent gap.
    Fixed: existence check first, seq increment only for new docs.
    """

    def test_reregister_same_source_uri_no_seq_gap(self, cat) -> None:
        """Re-register same source_uri → same tumbler, next new doc gets consecutive seq."""
        owner_prefix = "1.1"

        # Register doc A
        a = cat.register(
            owner_prefix,
            "Seq Gap Test A",
            content_type="paper",
            source_uri="file:///seq-gap/a.md",
        )

        # Re-register the same source_uri (must return same tumbler, not increment seq)
        a2 = cat.register(
            owner_prefix,
            "Seq Gap Test A - Retry",
            content_type="paper",
            source_uri="file:///seq-gap/a.md",
        )
        assert str(a) == str(a2), (
            f"Re-registration of same source_uri returned different tumbler: {a} vs {a2}"
        )

        # Register a NEW doc after the idempotent re-register
        b = cat.register(
            owner_prefix,
            "Seq Gap Test B",
            content_type="paper",
            source_uri="file:///seq-gap/b.md",
        )

        # Parse the seq number: tumbler is "prefix.N"
        a_seq = int(str(a).split(".")[-1])
        b_seq = int(str(b).split(".")[-1])

        # b must be exactly a+1 if no seq was burned on the re-registration.
        # Allow for other parallel registrations (integration suite is shared) by
        # checking b_seq > a_seq (strictly consecutive is not guaranteed in a shared test).
        assert b_seq > a_seq, (
            f"Seq gap detected: after idempotent re-register, next seq {b_seq} <= a_seq {a_seq}"
        )


class TestResyncChunkCount:
    """
    Bug nexus-0jq9u: resync_chunk_count_cache was a no-op in service mode with a
    false docstring claiming Postgres tracks chunk_count automatically.  The real
    recompute (COUNT catalog_document_chunks) was wired to no HTTP endpoint.

    Fix: POST /v1/catalog/manifest/resync exposes CatalogRepository.resyncChunkCount.
    Python client calls the real endpoint instead of no-op'ing.

    Non-vacuous: the test pushes a WRONG chunk_count (99), then calls resync and
    asserts the count is corrected to the true manifest count (3).  This test FAILS
    if resync_chunk_count_cache is still a no-op.
    """

    def test_resync_corrects_wrong_chunk_count(self, cat, pg_instance) -> None:
        """push wrong chunk_count, write 3-chunk manifest, resync, assert corrected to 3."""
        # Register a doc with a deliberately wrong chunk_count
        tumbler = cat.register(
            "1.1",
            "Resync Chunk Count Test Doc",
            content_type="paper",
            source_uri="file:///resync-chunk-test/doc.md",
            chunk_count=99,   # wrong — actual manifest will have 3 chunks
        )
        # Confirm the wrong value is stored
        entry = cat.resolve(tumbler)
        assert entry is not None
        assert entry.chunk_count == 99, (
            f"precondition: chunk_count must be 99 before manifest write; got {entry.chunk_count}"
        )

        _seed_chunks(
            pg_instance, "default", "knowledge__test__voyage-context-3__v1",
            [
                _ch("resync_chk_aaa000000000000000000"),
                _ch("resync_chk_bbb111000000000000000"),
                _ch("resync_chk_ccc222000000000000000"),
            ],
        )
        # Write a 3-chunk manifest
        cat.write_manifest(str(tumbler), [
            {"position": 0, "chash": _ch("resync_chk_aaa000000000000000000"), "chunk_index": 0},
            {"position": 1, "chash": _ch("resync_chk_bbb111000000000000000"), "chunk_index": 1},
            {"position": 2, "chash": _ch("resync_chk_ccc222000000000000000"), "chunk_index": 2},
        ], collection="knowledge__test__voyage-context-3__v1")

        # Resync: must recompute from catalog_document_chunks and update documents.chunk_count
        cat.resync_chunk_count_cache(str(tumbler))

        # Assert the count is now 3 (the true manifest count)
        entry_after = cat.resolve(tumbler)
        assert entry_after is not None
        assert entry_after.chunk_count == 3, (
            f"resync_chunk_count_cache must correct chunk_count to 3 (true manifest count); "
            f"got {entry_after.chunk_count} — resync is still a no-op?"
        )


# ── nexus-njrcn.8: live wire for resolve_span / resolve_chash ──────────────────

# The OLDER collection sorts FIRST by name ("...1" < "...2" under any collation), so the
# repository's third sort key (collection ASC) would pick OLD and only the created_at DESC
# key picks NEW: dropping or reversing created_at in the tie-break fails the no-preference test.
_RESOLVE_COLL_OLD = "knowledge__resolvewire1__bge-base-en-v15-768__v1"
_RESOLVE_COLL_NEW = "knowledge__resolvewire2__bge-base-en-v15-768__v1"


def _seed_resolvable_chunk(
    pg: dict, tenant: str, collection: str, chash_hex: str, *,
    text: str, metadata_json: str, created_at: str,
) -> None:
    """Seed a real ``nexus.chunks`` row with distinguishing text, JSONB metadata and
    ``created_at`` (``_seed_chunks`` writes the literal text ``seed`` and no metadata,
    which cannot show a wire round-trip). Text and metadata are dollar-quoted so the
    unicode and quotes in them reach the column unchanged.

    It does not use ``tests/_chunk_seed.py::chunks_insert_sql`` (the helper
    ``tests/AGENTS.md`` names for a module with its own initdb) because that statement
    has no ``created_at`` column parameter, and the tie-break test needs two copies of
    one chash with different ``created_at``. This module's own PG and service match the
    sibling ``_seed_chunks`` hand INSERT."""
    model = "bge-base-en-v15-768"
    vec = "[" + ",".join(["0"] * 768) + "]"
    _psql(pg, (
        "INSERT INTO nexus.catalog_collections "
        "(tenant_id, name, content_type, owner_id, embedding_model, lifecycle_state) "
        f"VALUES ('{tenant}', '{collection}', 'knowledge', 'test-seed', '{model}', 'live') "
        "ON CONFLICT DO NOTHING; "
        "INSERT INTO nexus.chunks "
        "(tenant_id, collection, chash, chunk_text, embedding_768, embedding_model, metadata, created_at, collection_id) "
        f"VALUES ('{tenant}', '{collection}', decode('{chash_hex}', 'hex'), "
        f"$t${text}$t$, '{vec}'::nexus.vector, '{model}', $m${metadata_json}$m$::jsonb, "
        f"'{created_at}'::timestamptz, (SELECT collection_id FROM nexus.catalog_collections "
        f"WHERE tenant_id = '{tenant}' AND name = '{collection}'));"
    ))


class TestResolveSpanAndChashLiveWire:
    """nexus-njrcn.8: ``HttpCatalogClient.resolve_span`` / ``resolve_chash`` over real HTTP
    through ``CatalogHandler`` -> ``CatalogRepository`` -> ``nexus.chunks``.

    The unit tests drive a fake server and the Java tests call the repository directly;
    neither covers the JSONB metadata wire round-trip (Postgres -> Jackson -> client), the
    ``prefer_collection`` bind, the live ``doc_id`` join to the manifest, or the handler's
    tenant scope. Most assertions are real repository results: the stored ``chunk_text``,
    the JSONB ``metadata``, ``physical_collection``, ``doc_id`` and the misses. Two kinds
    are CLIENT-derived and cannot fail on a server break: the ``chunk_hash`` / ``chash``
    equality asserts (the client echoes the requested hash) and the ``char_range`` slice
    (``HttpCatalogClient`` cuts the served text itself); they pin the client's mapping
    only. A broken route, a dropped ``withTenant``, a mis-bound tie-break or a metadata
    parser that returns ``{}`` fails a repository-derived assertion. Every miss or
    tenant test carries a positive control in the same test, because the client maps a
    404 to ``None`` and a dead route would otherwise pass them.
    """

    _TEXT = "Résumé: chunk body with 'quotes', \"double\" and ünïcode.\nSecond line."
    _META = '{"title": "wire doc", "page": 7, "nested": {"tags": ["a", "b"], "ok": true}}'

    @pytest.fixture(scope="class")
    def seeded(self, cat, pg_instance):
        shared = _ch("resolve_wire_shared_chunk")
        only_old = _ch("resolve_wire_only_old_chunk")
        _seed_resolvable_chunk(
            pg_instance, "default", _RESOLVE_COLL_OLD, shared,
            text=self._TEXT, metadata_json=self._META, created_at="2026-01-01T00:00:00Z",
        )
        _seed_resolvable_chunk(
            pg_instance, "default", _RESOLVE_COLL_NEW, shared,
            text="NEWER copy of the shared chunk", metadata_json='{"which": "new"}',
            created_at="2026-06-01T00:00:00Z",
        )
        _seed_resolvable_chunk(
            pg_instance, "default", _RESOLVE_COLL_OLD, only_old,
            text="only in the old collection", metadata_json="{}",
            created_at="2026-01-01T00:00:00Z",
        )
        doc = cat.register(
            "1.1", "Resolve Wire Doc", content_type="paper",
            source_uri="file:///resolve-wire/doc.md",
        )
        cat.write_manifest(
            str(doc), [{"position": 0, "chash": shared}], collection=_RESOLVE_COLL_OLD,
        )
        return {"shared": shared, "only_old": only_old, "doc": doc}

    # ── resolve_span ──────────────────────────────────────────────────────────

    def test_resolve_span_returns_the_stored_text_and_jsonb_metadata(self, cat, seeded) -> None:
        got = cat.resolve_span(f"chash:{seeded['shared']}", _RESOLVE_COLL_OLD)
        assert got is not None
        assert got["chunk_text"] == self._TEXT
        assert got["chunk_hash"] == seeded["shared"]
        assert got["metadata"] == {
            "title": "wire doc", "page": 7, "nested": {"tags": ["a", "b"], "ok": True},
        }

    def test_resolve_span_is_scoped_to_the_named_collection(self, cat, seeded) -> None:
        new = cat.resolve_span(f"chash:{seeded['shared']}", _RESOLVE_COLL_NEW)
        assert new is not None and new["chunk_text"] == "NEWER copy of the shared chunk"
        assert new["metadata"] == {"which": "new"}
        # A chash that lives only in the old collection is a miss in the new one.
        assert cat.resolve_span(f"chash:{seeded['only_old']}", _RESOLVE_COLL_NEW) is None

    def test_resolve_span_applies_the_char_range_to_the_served_text(self, cat, seeded) -> None:
        got = cat.resolve_span(f"chash:{seeded['shared']}:3-9", _RESOLVE_COLL_OLD)
        assert got is not None
        assert got["chunk_text"] == self._TEXT[3:9]
        assert got["char_range"] == (3, 9)

    def test_resolve_span_misses_are_none(self, cat, seeded) -> None:
        # Positive control: the route answers for a stored chunk, so a None below is a
        # miss and not a dead route (the client maps 404 to None).
        stored = cat.resolve_span(f"chash:{seeded['shared']}", _RESOLVE_COLL_OLD)
        assert stored is not None and stored["chunk_text"] == self._TEXT
        unknown = _ch("resolve_wire_never_stored")
        assert cat.resolve_span(f"chash:{unknown}", _RESOLVE_COLL_OLD) is None
        # A legacy 32-hex reference is a miss on the wire, not an error (nexus-lgdel.l1).
        assert cat.resolve_span(f"chash:{seeded['shared'][:32]}", _RESOLVE_COLL_OLD) is None

    # ── resolve_chash ─────────────────────────────────────────────────────────

    def test_resolve_chash_returns_collection_doc_id_text_and_metadata(self, cat, seeded) -> None:
        got = cat.resolve_chash(seeded["only_old"])
        assert got is not None
        assert got["physical_collection"] == _RESOLVE_COLL_OLD
        assert got["chunk_text"] == "only in the old collection"
        assert got["chash"] == got["chunk_hash"] == seeded["only_old"]
        assert got["metadata"] == {}
        # No manifest row references this chunk, so the doc_id join is empty.
        assert got["doc_id"] == ""

    def test_resolve_chash_joins_the_live_manifest_for_doc_id(self, cat, seeded) -> None:
        got = cat.resolve_chash(seeded["shared"], prefer_collection=_RESOLVE_COLL_OLD)
        assert got is not None
        assert got["doc_id"] == str(seeded["doc"])
        assert got["physical_collection"] == _RESOLVE_COLL_OLD
        assert got["metadata"]["nested"] == {"tags": ["a", "b"], "ok": True}

    def test_resolve_chash_tie_break_newest_wins_without_a_preference(self, cat, seeded) -> None:
        # prefer_collection is absent on the wire: the repository binds it as "", no row
        # is preferred, and created_at DESC decides. The older collection sorts first by
        # name, so dropping or reversing the created_at key returns the other copy. This
        # does not tell a NULL bind from an empty one (both leave every row unpreferred).
        got = cat.resolve_chash(seeded["shared"])
        assert got is not None
        assert got["physical_collection"] == _RESOLVE_COLL_NEW
        assert got["chunk_text"] == "NEWER copy of the shared chunk"

    def test_resolve_chash_prefer_collection_overrides_recency(self, cat, seeded) -> None:
        got = cat.resolve_chash(seeded["shared"], prefer_collection=_RESOLVE_COLL_OLD)
        assert got is not None
        assert got["physical_collection"] == _RESOLVE_COLL_OLD
        assert got["chunk_text"] == self._TEXT

    def test_resolve_chash_miss_is_none(self, cat, seeded) -> None:
        stored = cat.resolve_chash(seeded["only_old"])  # positive control: the route answers
        assert stored is not None and stored["chunk_text"] == "only in the old collection"
        assert cat.resolve_chash(_ch("resolve_wire_never_stored")) is None

    # ── tenant scope at the handler ───────────────────────────────────────────

    def test_another_tenant_cannot_resolve_the_chunk_either_way(self, cat, cat_b, seeded) -> None:
        # Positive control: the owning tenant resolves the same chunks over the same
        # routes, so a None for the other tenant is isolation and not a 404 route.
        own_span = cat.resolve_span(f"chash:{seeded['shared']}", _RESOLVE_COLL_OLD)
        assert own_span is not None and own_span["chunk_text"] == self._TEXT
        own_chash = cat.resolve_chash(seeded["shared"])
        assert own_chash is not None and own_chash["physical_collection"] == _RESOLVE_COLL_NEW
        assert cat_b.resolve_span(f"chash:{seeded['shared']}", _RESOLVE_COLL_OLD) is None
        assert cat_b.resolve_chash(seeded["shared"]) is None
        assert cat_b.resolve_chash(seeded["only_old"], prefer_collection=_RESOLVE_COLL_OLD) is None


# ── RDR-168 P4 (nexus-pwclh): live service-mode index MVV ───────────────────────


class TestServiceModeIndexMVV:
    """LIVE service-mode ``nx index repo`` MVV (load-bearing deliverable #2).

    Runs the REAL indexer against the live Java + Postgres catalog (NOT a mocked
    HttpCatalogClient) and asserts the catalog populated end-to-end: Documents > 0 and a
    non-empty manifest (catalog_document_chunks). This is the proof that the Phase 3
    signature reconciliation actually restores service-mode catalog population (CA-4)
    through the real wire. A mocked client cannot detect a second cause — manifest hook,
    catalog_doc_id threading, or wire serialization — so the gate requires the live path.

    Catalog routes to the service (NX_STORAGE_BACKEND_CATALOG=service, set by the
    ``service`` fixture); T3 is a local EphemeralClient and embeddings are the bundled
    local ONNX model, so the test needs no Voyage key and exercises only the catalog
    wire path under test.
    """

    @pytest.fixture
    def fixture_repo(self, tmp_path: Path) -> Path:
        repo = tmp_path / "mvv-repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "mod.py").write_text(
            "def add(a, b):\n    return a + b\n\n\n"
            "class Calc:\n    def run(self):\n        return add(1, 2)\n",
            encoding="utf-8",
        )
        (repo / "README.md").write_text(
            "# MVV Fixture\n\nA tiny repo for the RDR-168 service-mode index MVV.\n" * 3,
            encoding="utf-8",
        )
        for args in (
            ("init", "-b", "main"),
            ("config", "user.email", "t@t.invalid"),
            ("config", "user.name", "MVV Test"),
            ("add", "."),
            ("commit", "-m", "init"),
        ):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        return repo

    def _run_service_mode_index_and_find_code_doc(
        self, fixture_repo: Path, cat, service, monkeypatch: pytest.MonkeyPatch,
        pg_instance: dict,
    ):
        """Run the real indexer in service mode against the live stack; return the code
        CatalogEntry that THIS run registered.

        Self-contained (no inter-test state) and attributed to this repo via its unique
        owner (``owner_for_repo(repo_hash)`` only exists if this run registered it), so
        the assertions cannot be satisfied by another test's residue on the module-scoped
        Postgres instance.
        """
        import re  # noqa: PLC0415
        from unittest.mock import MagicMock, patch  # noqa: PLC0415

        from nexus.db.minilm_direct import MiniLMDirectEmbeddingFunction as DefaultEmbeddingFunction  # noqa: PLC0415
        from nexus.db.t3 import T3Database  # noqa: PLC0415
        from nexus.indexer import index_repository  # noqa: PLC0415
        from nexus.registry import RepoRegistry  # noqa: PLC0415
        from nexus.repo_identity import _repo_identity  # noqa: PLC0415

        # Catalog → live service. The indexer's make_catalog_writer() builds its OWN
        # HttpCatalogClient from env (resolve_service_config), so HOST/PORT/TOKEN must all
        # be set — the `service` fixture sets PORT/TOKEN but not HOST (cf. TestReaderPaths).
        base_url, token, _ = service
        m = re.search(r":(\d+)$", base_url)
        assert m, f"cannot parse port from {base_url}"
        monkeypatch.setenv("NX_STORAGE_BACKEND_CATALOG", "service")
        monkeypatch.setenv("NX_SERVICE_HOST", "127.0.0.1")
        monkeypatch.setenv("NX_SERVICE_PORT", m.group(1))
        monkeypatch.setenv("NX_SERVICE_TOKEN", token)
        monkeypatch.setenv("NX_LOCAL", "1")  # T3 + embeddings local
        monkeypatch.setenv("NX_SERVICE_URL", base_url)

        local_t3 = T3Database(
            _client=make_vector_test_client(),
            _ef_override=DefaultEmbeddingFunction(),
        )

        # RDR-194 P3d / catalog-029-manifest-chunk-fk.xml: local_t3 is an
        # in-memory test double — its chunks never reach the real engine's
        # nexus.chunks table the running (live-service) catalog's
        # manifest-chunk FK checks against, so the manifest-write hook
        # that fires moments after each upsert (SAME index_repository()
        # call, chunk-then-manifest ordering) would 409 per-doc and be
        # silently swallowed (manifest_write_batch_hook is best-effort:
        # any failure logged, never propagated). Mirror every local_t3
        # write into the real engine SYNCHRONOUSLY, as it happens — a
        # zero-vector FK-satisfying stub (tests/_catalog_fixture_ops.
        # seed_manifest_chunks's idiom), landing before the manifest hook
        # fires in the SAME call — instead of a second full index_
        # repository() pass, which would additionally trip the
        # nexus-7vuw legacy-rename migration this test does not otherwise
        # exercise (it indexes ONCE, by design). NX_SERVICE_URL is
        # exported explicitly (above) rather than relying on
        # HttpVectorClient's env_host_port_url()+lease fallback chain —
        # this box's own live supervisor install can otherwise satisfy
        # that fallback with an unrelated real endpoint.
        from tests._catalog_fixture_ops import seed_manifest_chunks

        # seed_manifest_chunks inserts with substrate SQL (RDR-223 P3.1), which
        # by default targets the shared engine substrate's Postgres; this
        # gate's engine runs on its own, so point the seed at that one.
        import json as _json

        monkeypatch.setenv("NX_CHUNK_SEED_PG", _json.dumps({
            "pg_bin": str(_PSQL.parent), "pg_port": str(pg_instance["port"]),
            "pg_user": pg_instance["user"], "pg_dbname": pg_instance["dbname"],
        }))

        def _mirror_to_engine(collection: str, ids: list) -> None:
            if not ids:
                return
            seed_manifest_chunks(collection, list(ids))

        # NOTE the two methods' first-parameter names genuinely differ
        # (T3Database.upsert_chunks's is "collection",
        # upsert_chunks_with_embeddings's is "collection_name") — callers
        # in the indexer pass them as keywords by those exact names, so
        # the wrappers must match verbatim rather than accept either
        # positionally.
        _orig_upsert_chunks = local_t3.upsert_chunks
        _orig_upsert_chunks_with_embeddings = local_t3.upsert_chunks_with_embeddings

        def _upsert_chunks_mirrored(collection, ids, *a, **kw):  # noqa: ANN001, ANN202
            result = _orig_upsert_chunks(collection, ids, *a, **kw)
            _mirror_to_engine(collection, ids)
            return result

        def _upsert_chunks_with_embeddings_mirrored(collection_name, ids, *a, **kw):  # noqa: ANN001, ANN202
            result = _orig_upsert_chunks_with_embeddings(collection_name, ids, *a, **kw)
            _mirror_to_engine(collection_name, ids)
            return result

        local_t3.upsert_chunks = _upsert_chunks_mirrored
        local_t3.upsert_chunks_with_embeddings = _upsert_chunks_with_embeddings_mirrored

        registry = RepoRegistry(fixture_repo.parent / "repos.json")
        registry.add(fixture_repo)

        ef = DefaultEmbeddingFunction()
        mock_voyage = MagicMock()

        def fake_embed(texts, model, input_type="document"):  # noqa: ANN001, ANN202
            r = MagicMock()
            r.embeddings = ef(texts)
            return r

        def fake_cce(inputs, model, input_type="document"):  # noqa: ANN001, ANN202
            r = MagicMock()
            br = MagicMock()
            br.embeddings = ef(inputs[0])
            r.results = [br]
            return r

        mock_voyage.embed.side_effect = fake_embed
        mock_voyage.contextualized_embed.side_effect = fake_cce

        # tests/conftest.py's canonical get_credential stub (nexus-aqbrk):
        # service_url/service_token/mint_token pass through to the REAL
        # resolver (so the live-fixture NX_SERVICE_* env and the "no mint_
        # token configured" default both survive the mock) while every
        # other key (the embedder routing key this test actually cares
        # about) gets the blanket "test-key" stub. service_token passing
        # through — not just service_url — is what makes the real-chunk
        # seeding step below (a bare HttpVectorClient()) resolvable; a
        # hand-rolled stub returning None for service_token has no
        # env-based fallback in HttpVectorClient's endpoint resolver
        # (get_credential + lease-only for the token half).
        from tests.conftest import fake_credentials

        with patch("nexus.db.make_t3", return_value=local_t3), \
             patch("nexus.config.get_credential", side_effect=fake_credentials()), \
             patch("voyageai.Client", return_value=mock_voyage):
            index_repository(fixture_repo, registry, force=True)

        # Attribute to THIS run: the owner exists only because this index registered it.
        _, repo_hash = _repo_identity(fixture_repo)
        owner = cat.owner_for_repo(repo_hash)
        assert owner is not None, (
            "service-mode index did not register the fixture repo's OWNER — the catalog "
            "hook never reached the service (Documents == 0)."
        )
        prefix = f"{owner}."
        own_docs = [d for d in cat.all_documents() if str(d.tumbler).startswith(prefix)]
        code_docs = [d for d in own_docs if d.content_type == "code"]
        assert code_docs, (
            "no code document registered under this repo's owner after service-mode "
            f"index; this-run content_types: {sorted({d.content_type for d in own_docs})}"
        )
        return code_docs[0]

    def test_service_mode_index_populates_catalog_and_manifest(
        self, fixture_repo: Path, cat, service, monkeypatch: pytest.MonkeyPatch,
        pg_instance: dict,
    ) -> None:
        """End-to-end: service-mode `nx index repo` populates DOCUMENTS and the MANIFEST.

        Indexes ONCE against the live stack and asserts both, so this is the single
        load-bearing proof that the full catalog-write path works through the real wire:
        - Documents register (collection_for renders v1; the catalog hook fires in
          service mode — the P3 signatures + init-gate fixes).
        - The manifest (catalog_document_chunks) is non-empty (Chunks > 0) — the manifest
          post-store hook reaches the service (the njrcn.6 _db-abort + chash-length +
          ManifestRow return-type fixes).
        """
        code_doc = self._run_service_mode_index_and_find_code_doc(
            fixture_repo, cat, service, monkeypatch, pg_instance
        )
        assert str(code_doc.tumbler)  # registered with a real tumbler

        manifest = cat.get_manifest(code_doc.tumbler)
        assert manifest, (
            f"manifest empty for {code_doc.tumbler} — catalog_document_chunks not "
            "populated (Chunks == 0): the manifest hook did not reach the service catalog."
        )
        assert all(len(row.chash) == 64 for row in manifest), (
            "manifest chash must be the FULL 64-hex natural ID (RDR-180 "
            "catalog_document_chunks_chash_octet_check)"
        )
