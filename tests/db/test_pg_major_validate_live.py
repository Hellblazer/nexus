# SPDX-License-Identifier: AGPL-3.0-or-later
"""The migration's validation against a real PostgreSQL 19 from the bundle (nexus-3rc7t.11). No engine, no JVM.

A "source" cluster is built in the engine's shape (pgvector in schema ``nexus``, a tenant-partitioned chunk table with
HNSW and GIN indexes and one per-collection partial HNSW index, forced row security) and its manifest is taken. Each
test then validates a copy of its data directory, as the migration validates the upgraded one. The logic of each
failure is in ``test_pg_major_validate.py``; this file proves the statements run on a real server and that a healthy
cluster passes them.

The bundle is the pinned engine tag's once that tag's default is PostgreSQL 19, and :data:`PG19_TAG`'s before then,
downloaded once through the product's signed-download seam into the per-tag test cache. A bundle that cannot be
provisioned, or is not PostgreSQL 19, is an ERROR here and never a skip: with a skip this file would pass having
examined nothing.

The migration's source is PostgreSQL 17, so one case takes a manifest on a real 17 cluster, built from the 17.12
variant that :data:`~nexus.daemon.pg_bundle_source.PG17_SOURCE_TAG` publishes.
"""
from __future__ import annotations

import contextlib
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from nexus._locking import lock_file, unlock_file
from nexus._winsec import grant_user_tree_access
from nexus.bounded_subprocess import run_bounded
from nexus.daemon import binary_install
from nexus.daemon.binary_install import PINNED_SERVICE_TAG
from nexus.daemon.pg_bundle_source import PG17_SOURCE_TAG, _release_identity, bundle_source
from nexus.db import pg_provision as pp
from nexus.db.pg_bundle import ensure_pg_bundle, extracted_bin_dir
from nexus.db.pg_upgrade import validate as v
from nexus.db.pg_upgrade.engine_smoke import verified_sql_groups
from nexus.db.pg_upgrade.private_server import PrivateServer, PsqlRunner
from tests._child_process import integration_pg_conf, pg_data_tempdir
from tests.db._service_fixture import _install_pg_bundle_with_tuf_retry, substrate_cache_root

pytestmark = pytest.mark.no_service_jar

#: A published engine tag whose default bundle is PostgreSQL 19, for as long as the pin's is 17.
PG19_TAG = "engine-service-v1.0.3"
PASSWORD = "nxv-live-test-password"
ROWS_PER_COLLECTION = 500
TENANTS = ("t1", "t2")
#: Rows a tenant's leaf holds: above ``hnsw.ef_search``, so the recall measured is the index's, not a full scan's.
LEAF_ROWS = 3 * ROWS_PER_COLLECTION
PCI = "nexus.pci_chunks_t1_1"
ORDER_INDEX = "nexus.catalog_documents_order"

_SCHEMA = f"""
CREATE SCHEMA nexus;
CREATE EXTENSION vector SCHEMA nexus;
CREATE EXTENSION pg_trgm SCHEMA nexus;
CREATE EXTENSION pg_background SCHEMA nexus;

CREATE TABLE nexus.chunks (
    tenant_id text NOT NULL, collection_id bigint NOT NULL, chash bytea NOT NULL, chunk_text text NOT NULL,
    embedding_384 nexus.vector(384),
    chunk_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, chunk_text)) STORED,
    CONSTRAINT chunks_pk PRIMARY KEY (tenant_id, collection_id, chash)
) PARTITION BY LIST (tenant_id);
CREATE TABLE nexus.chunks_t1 PARTITION OF nexus.chunks FOR VALUES IN ('t1');
CREATE TABLE nexus.chunks_t2 PARTITION OF nexus.chunks FOR VALUES IN ('t2');

SELECT pg_catalog.setseed(0.42);
INSERT INTO nexus.chunks (tenant_id, collection_id, chash, chunk_text, embedding_384)
SELECT t.tenant, c.collection, sha256(convert_to(t.tenant || c.collection || '-' || g, 'UTF8')),
       'chunk ' || g || ' of collection ' || c.collection || ' for ' || t.tenant,
       (SELECT array_agg(random() - 0.5)::real[] FROM generate_series(1, 384) d WHERE g > 0)::nexus.vector
FROM unnest(ARRAY['t1', 't2']) t(tenant), generate_series(1, 3) c(collection),
     generate_series(1, {ROWS_PER_COLLECTION}) g;

CREATE INDEX idx_chunks_embedding_384 ON nexus.chunks USING hnsw (embedding_384 nexus.vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
CREATE INDEX pci_chunks_t1_1 ON nexus.chunks_t1 USING hnsw (embedding_384 nexus.vector_cosine_ops)
    WITH (m = 16, ef_construction = 200) WHERE collection_id = 1;
CREATE INDEX idx_chunks_trgm ON nexus.chunks USING gin (chunk_text nexus.gin_trgm_ops);
CREATE INDEX idx_chunks_tsv ON nexus.chunks USING gin (chunk_tsv);
ALTER TABLE nexus.chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE nexus.chunks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON nexus.chunks USING (tenant_id = current_setting('nexus.tenant', true));
ANALYZE nexus.chunks;

CREATE FUNCTION nexus.order_key(n integer) RETURNS integer LANGUAGE sql IMMUTABLE AS 'SELECT n';
CREATE TABLE nexus.catalog_documents (tenant_id text, tumbler integer, PRIMARY KEY (tenant_id, tumbler));
INSERT INTO nexus.catalog_documents SELECT 't1', g FROM generate_series(1, 2000) g;
CREATE INDEX catalog_documents_order ON nexus.catalog_documents (nexus.order_key(tumbler));
"""


@dataclass
class Source:
    bins: pp.PgBinaries
    root: Path
    pgdata: Path
    user: str
    manifest: v.SourceManifest

    def copy(self, name: str) -> Path:
        target = self.root / name
        shutil.copytree(self.pgdata, target, symlinks=True)
        return target

    def validate(self, pgdata: Path, workdir: Path) -> v.ValidationVerdict:
        return v.validate_target(
            self.bins, pgdata, self.manifest, user=self.user, password=PASSWORD, workdir=workdir,
        )

    def change(self, pgdata: Path, workdir: Path, sql: str) -> None:
        """Run *sql* in the nexus database of *pgdata*, on a server of its own."""
        with PrivateServer(self.bins, pgdata, workdir) as server:
            self.runner(server.port).execute("nexus", sql)

    def ask(self, pgdata: Path, workdir: Path, sql: str) -> list[dict]:
        with PrivateServer(self.bins, pgdata, workdir) as server:
            return self.runner(server.port).rows("nexus", sql)

    def manifest_of(self, pgdata: Path, workdir: Path) -> v.SourceManifest:
        """The manifest of a changed copy, for a test whose source has to differ from the shared one."""
        with PrivateServer(self.bins, pgdata, workdir) as server:
            return v.take_manifest(self.runner(server.port))

    def runner(self, port: int) -> PsqlRunner:
        return PsqlRunner(self.bins.psql, port=port, user=self.user, password=PASSWORD)


def _pg19_bin_dir() -> Path:
    pinned = re.fullmatch(r"engine-service-v(\d+)\.\d+\.\d+", PINNED_SERVICE_TAG or "")
    tag = PINNED_SERVICE_TAG if pinned and int(pinned.group(1)) >= 1 else PG19_TAG
    cache_dir = substrate_cache_root() / tag
    if (cached := extracted_bin_dir(cache_dir)) is not None:
        return cached
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    # The substrate's lock for this tag, so parallel workers do not extract into one directory.
    with (cache_dir.parent / f"{tag}.provision.lock").open("a+") as lock_fh:
        lock_file(lock_fh, blocking=True)
        try:
            if (cached := extracted_bin_dir(cache_dir)) is not None:
                return cached
            (cache_dir / "service").mkdir(parents=True, exist_ok=True)
            _install_pg_bundle_with_tuf_retry(tag, cache_dir)
            return ensure_pg_bundle(cache_dir, search_dirs=[cache_dir / "service"])
        finally:
            unlock_file(lock_fh)


def _pg17_bin_dir() -> Path:
    """The 17.12 variant: the asset the product picks for a PostgreSQL 17 data directory, through its signed
    download. ``install_pg_bundle`` itself refuses to place it for such a directory with no extracted tree, so the
    archive is put in place here."""
    cache_dir = substrate_cache_root() / f"{PG17_SOURCE_TAG}-pg17.12"
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    with (cache_dir.parent / f"{cache_dir.name}.provision.lock").open("a+") as lock_fh:
        lock_file(lock_fh, blocking=True)
        try:
            if (cached := extracted_bin_dir(cache_dir)) is not None:
                return cached
            asks = cache_dir / "asks-as-17"
            (asks / "postgres").mkdir(parents=True, exist_ok=True)
            (asks / "postgres" / "PG_VERSION").write_text("17\n", encoding="ascii")
            wanted = bundle_source(asks, PG17_SOURCE_TAG)
            assert wanted.pg_major == 17 and wanted.vector, wanted
            (cache_dir / "service").mkdir(exist_ok=True)
            archive, _, _ = binary_install._fetch_verified(
                wanted.tag, wanted.asset, cache_dir / "service", None,
                identity_regexp=_release_identity(wanted.tag),
            )
            archive.replace(binary_install.pg_bundle_dest(cache_dir))
            return ensure_pg_bundle(cache_dir, search_dirs=[cache_dir / "service"])
        finally:
            unlock_file(lock_fh)


def _checked_bins(bin_dir: Path, release: str) -> pp.PgBinaries:
    """The binaries under *bin_dir*, which must be PostgreSQL *release* (a version prefix)."""
    bins = pp.PgBinaries.from_dir(bin_dir)
    if not bins.all_present():
        pytest.fail(f"no PostgreSQL bundle: {bins.missing_names()} missing under {bins.bin_dir}")
    done = run_bounded(
        [str(bins.pg_ctl), "--version"], env=pp._bundle_lib_env([str(bins.pg_ctl)], None), timeout=60,
    )
    version = done.stdout.strip()
    if done.returncode != 0 or not version.rsplit(" ", 1)[-1].startswith(release):
        pytest.fail(f"this test needs the PostgreSQL {release} bundle, found {version!r} under {bins.bin_dir}")
    return bins


def _bins() -> pp.PgBinaries:
    """The PostgreSQL 19 binaries, the migration's target."""
    return _checked_bins(_pg19_bin_dir(), "19.")


@contextlib.contextmanager
def _new_cluster(bins: pp.PgBinaries, user: str, prefix: str) -> Iterator[tuple[Path, Path]]:
    """A fresh, stopped cluster of *bins*: the directory it lives in, removed on exit, and its data directory."""
    root = Path(pg_data_tempdir(prefix))
    try:
        pgdata, pwfile = root / "source", root / "pwfile"
        pwfile.write_text(PASSWORD + "\n", encoding="utf-8")
        argv = pp._initdb_argv(bins, pgdata, user, auth="scram-sha-256", pwfile=str(pwfile))
        done = run_bounded(argv, env=pp._bundle_lib_env(argv, None), timeout=180)
        assert done.returncode == 0, done.stderr
        with (pgdata / "postgresql.conf").open("a", encoding="utf-8") as conf:
            conf.write("\n" + integration_pg_conf(str(pgdata)))
        yield root, pgdata
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module")
def source() -> Iterator[Source]:
    bins = _bins()
    user = pp.bootstrap_superuser()
    with _new_cluster(bins, user, "nexus_pg_validate_") as (root, pgdata):
        with PrivateServer(bins, pgdata, root / "source-server") as server:
            runner = PsqlRunner(bins.psql, port=server.port, user=user, password=PASSWORD)
            runner.execute("postgres", "CREATE DATABASE nexus")
            runner.execute("nexus", _SCHEMA)
            manifest = v.take_manifest(runner)
        # What the migration does with it: written to disk and read back.
        yield Source(bins, root, pgdata, user, v.SourceManifest.from_dict(manifest.to_dict()))


@pytest.fixture
def server_work(tmp_path: Path) -> Path:
    # The restricted Windows postmaster must be able to create its log.
    # pytest's private temp directory can be owned by Administrators.
    grant_user_tree_access(tmp_path)
    return tmp_path


def _checks(verdict: v.ValidationVerdict) -> set[str]:
    return {f.check for f in verdict.failures}


def test_the_manifest_holds_what_the_source_holds(source: Source) -> None:
    db = source.manifest.databases["nexus"]
    assert db.tables["nexus.chunks_t1"] == db.tables["nexus.chunks_t2"] == LEAF_ROWS
    assert sorted(db.groups["nexus.chunks"]) == [
        (t, str(c), ROWS_PER_COLLECTION) for t in TENANTS for c in (1, 2, 3)
    ]
    assert len(db.queries) == len(TENANTS) * 3 * v.QUERIES_PER_GROUP
    # Each query is a stored vector, so its nearest row is itself, at distance zero.
    assert all(len(q.top) == v.EXACT_K + v.EXACT_MARGIN and abs(q.top[0][1]) < 1e-6 for q in db.queries)
    assert db.extensions["vector"] and "pg_background" in db.extensions
    assert {m for _, _, m in db.indexes} == {"btree", "gin", "hnsw"}
    assert set(db.recall) == {name for name, _, method in db.indexes if method == "hnsw" and "_t" in name}
    assert len(db.recall) == 3 and all(r >= v.HNSW_RECALL_THRESHOLD for r in db.recall.values())


def test_a_faithful_copy_passes_every_check(source: Source, server_work: Path) -> None:
    target = source.copy("faithful")

    verdict = source.validate(target, server_work / "work")

    assert (target / "PG_VERSION").read_text().strip() == "19"
    assert verdict.ok, verdict.failures
    assert verdict.repaired == ()
    seen = verdict.examined
    assert seen["databases"] >= 2  # nexus, postgres, template1
    assert seen["btree_indexes"] > 100  # the system catalogs' and the data's
    assert seen["gin_indexes"] >= 4  # two leaves, two indexes each
    assert seen["exact_queries"] == len(source.manifest.databases["nexus"].queries)
    assert seen["hnsw_probed"] == 3  # two leaf indexes and the per-collection one
    probes = {p.index: p for p in verdict.probes}
    assert probes[PCI].used_index == PCI and probes[PCI].rows == ROWS_PER_COLLECTION
    assert all(p.recall >= v.HNSW_RECALL_THRESHOLD and p.used_index for p in verdict.probes)
    assert {p.rows for p in verdict.probes} == {LEAF_ROWS, ROWS_PER_COLLECTION}
    assert {p.index: p.baseline for p in verdict.probes} == source.manifest.databases["nexus"].recall
    assert Path(verdict.server_log).is_file()
    assert source.ask(target, server_work / "ask", "SELECT extname FROM pg_extension WHERE extname = 'amcheck'") == []


def test_a_corrupt_btree_is_reindexed_and_the_copy_then_passes(source: Source, server_work: Path) -> None:
    target = source.copy("corrupt")
    # The index was built on n; the function now says -n, so no row has the entry it should. bt_index_check finds
    # that with heapallindexed, and a REINDEX repairs it.
    source.change(
        target, server_work / "change",
        "CREATE OR REPLACE FUNCTION nexus.order_key(n integer) RETURNS integer LANGUAGE sql IMMUTABLE AS 'SELECT -n'",
    )

    verdict = source.validate(target, server_work / "work")

    assert verdict.ok, verdict.failures
    assert [(r.database, r.index) for r in verdict.repaired] == [("nexus", ORDER_INDEX)]


def test_a_lost_row_and_a_lost_index_are_each_named(source: Source, server_work: Path) -> None:
    target = source.copy("lossy")
    lost = source.manifest.databases["nexus"].queries[0]
    source.change(
        target, server_work / "change",
        f"DELETE FROM nexus.chunks WHERE embedding_384 OPERATOR(nexus.=) '{lost.query}'::nexus.vector;\n"
        f"DROP INDEX {PCI}",
    )

    verdict = source.validate(target, server_work / "work")

    assert not verdict.ok
    assert {"counts", "indexes", "exact_search"} <= _checks(verdict)
    assert ("indexes", PCI) in {(f.check, f.subject) for f in verdict.failures}
    counted = {f.subject for f in verdict.failures if f.check == "counts"}
    assert f"nexus.chunks_{lost.tenant}" in counted and "nexus.chunks by tenant and collection" in counted


def test_a_cluster_with_a_running_server_is_refused_and_left_running(source: Source, server_work: Path) -> None:
    target = source.copy("busy")
    with PrivateServer(source.bins, target, server_work / "first") as server:
        verdict = source.validate(target, server_work / "second")

        assert _checks(verdict) == {"server"} and "already running" in verdict.failures[0].detail
        assert source.runner(server.port).rows("nexus", "SELECT 1 AS one") == [{"one": 1}]


#: A second embedding model, in the default tenant: eleven serving collections of one model, then a model whose
#: largest collection is quarantined and whose serving one is too small for the ten largest groups.
_TWO_MODELS = """
ALTER TABLE nexus.chunks ADD COLUMN embedding_model text NOT NULL DEFAULT 'model-a';
CREATE TABLE nexus.chunks_default PARTITION OF nexus.chunks FOR VALUES IN ('default');
INSERT INTO nexus.chunks (tenant_id, collection_id, chash, chunk_text, embedding_384, embedding_model)
SELECT 'default', c.id, sha256(convert_to('default' || c.id || '-' || g, 'UTF8')), 'chunk ' || g || ' of ' || c.id,
       (SELECT array_agg(random() - 0.5)::real[] FROM generate_series(1, 384) d WHERE g > 0)::nexus.vector, c.model
FROM (SELECT id, 'model-a' AS model, 30 AS n FROM generate_series(101, 111) id
      UNION ALL VALUES (112, 'model-b', 5), (113, 'model-b', 20)) c, LATERAL generate_series(1, c.n) g;
CREATE TABLE nexus.catalog_collections (
    tenant_id text NOT NULL, collection_id bigint NOT NULL, embedding_model text NOT NULL,
    lifecycle_state text NOT NULL, PRIMARY KEY (tenant_id, collection_id));
INSERT INTO nexus.catalog_collections
SELECT DISTINCT tenant_id, collection_id, embedding_model,
       CASE WHEN collection_id = 113 THEN 'quarantine' ELSE 'live' END
FROM nexus.chunks WHERE tenant_id = 'default';
ANALYZE nexus.chunks;
"""


def test_every_embedding_model_of_the_default_tenant_has_exact_evidence(source: Source, server_work: Path) -> None:
    target = source.copy("two-models")
    source.change(target, server_work / "change", _TWO_MODELS)
    manifest = source.manifest_of(target, server_work / "manifest")

    verdict = v.validate_target(
        source.bins, target, manifest, user=source.user, password=PASSWORD, workdir=server_work / "work",
    )

    assert verdict.ok, verdict.failures
    sampled = {q.collection for q in manifest.databases["nexus"].queries if q.tenant == "default"}
    assert "112" in sampled and "113" not in sampled, "model-b is sampled from the collection the engine serves"
    with PrivateServer(source.bins, target, server_work / "ask") as server:
        groups = verified_sql_groups(manifest, verdict, source.runner(server.port))
    assert groups == {"model-a", "model-b"}


def test_an_index_the_planner_passes_over_is_measured_and_kept(source: Source, server_work: Path) -> None:
    """Two identical partial indexes: the planner takes one, so the other is measured with its siblings dropped,
    the leaf's partition of the parent index among them, in a transaction that is rolled back."""
    target = source.copy("twin")
    twin = PCI + "_twin"
    source.change(
        target, server_work / "change",
        f"CREATE INDEX {twin.removeprefix('nexus.')} ON nexus.chunks_t1 USING hnsw"
        " (embedding_384 nexus.vector_cosine_ops) WITH (m = 16, ef_construction = 200) WHERE collection_id = 1;\n"
        "ANALYZE nexus.chunks;",
    )
    manifest = source.manifest_of(target, server_work / "manifest")
    baselines = manifest.databases["nexus"].recall
    assert len({PCI, twin} & baselines.keys()) <= 1, "the source drops nothing, so a passed-over twin has no figure"

    verdict = v.validate_target(
        source.bins, target, manifest, user=source.user, password=PASSWORD, workdir=server_work / "work",
    )

    assert verdict.ok, verdict.failures
    assert verdict.examined["hnsw_probed"] == 4
    probes = {p.index: p for p in verdict.probes}
    assert {PCI, twin} <= probes.keys()
    assert all(p.used_index == p.index and p.recall >= v.HNSW_RECALL_THRESHOLD for p in verdict.probes)
    assert any("rolled-back" in note for note in verdict.notes), "one of the twins had to be measured alone"
    assert {p.index: p.baseline for p in verdict.probes} == {p.index: baselines.get(p.index) for p in verdict.probes}
    assert source.ask(
        target, server_work / "ask",
        "SELECT count(*) AS n FROM pg_class WHERE relname IN"
        " ('pci_chunks_t1_1', 'pci_chunks_t1_1_twin', 'idx_chunks_embedding_384')",
    ) == [{"n": 3}]


#: The transaction id the next write would get: every write takes one, a rolled-back DDL statement included.
_NEXT_XID = "SELECT pg_snapshot_xmax(pg_current_snapshot())::text AS xid"


def test_a_manifest_is_taken_on_a_postgresql_17_source_without_writing_to_it(server_work: Path) -> None:
    bins = _checked_bins(_pg17_bin_dir(), "17.12")
    user = pp.bootstrap_superuser()
    with _new_cluster(bins, user, "nexus_pg17_manifest_") as (_, pgdata):
        with (pgdata / "postgresql.conf").open("a", encoding="utf-8") as conf:
            conf.write("autovacuum = off\n")  # its ANALYZE takes transaction ids of its own
        with PrivateServer(bins, pgdata, server_work / "server") as server:
            runner = PsqlRunner(bins.psql, port=server.port, user=user, password=PASSWORD)
            runner.execute("postgres", "CREATE DATABASE nexus")
            runner.execute("nexus", _SCHEMA)

            def next_xid() -> str:
                return runner.rows("nexus", _NEXT_XID)[0]["xid"]

            before = next_xid()

            manifest = v.take_manifest(runner)

            assert next_xid() == before, "taking the manifest ran a transaction that wrote"
            # The check can see one: a drop that is rolled back takes an id.
            runner.rows("nexus", "SELECT 1 AS one", without_indexes=(PCI,))
            assert next_xid() != before

    db = manifest.databases["nexus"]
    assert db.tables["nexus.chunks_t1"] == db.tables["nexus.chunks_t2"] == LEAF_ROWS
    assert len(db.queries) == len(TENANTS) * 3 * v.QUERIES_PER_GROUP
    assert all(len(q.top) == v.EXACT_K + v.EXACT_MARGIN and abs(q.top[0][1]) < 1e-6 for q in db.queries)
    hnsw = {name for name, _, method in db.indexes if method == "hnsw" and "_t" in name}
    assert len(hnsw) == 3 and set(db.recall) == hnsw, "a baseline for both leaf indexes and the per-collection one"
    assert all(r >= v.HNSW_RECALL_THRESHOLD for r in db.recall.values())
    assert v.SourceManifest.from_dict(manifest.to_dict()) == manifest
