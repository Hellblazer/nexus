# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-xn3fr: recovery-bundle idempotency against the REAL engine.

The design's verification item (3): a re-import of the same bundle onto
the same catalog must MERGE, never duplicate — proven here against the
engine's actual duplicate-link contract (``co_discovered_by`` merge) and
its real ``/list?source_uri`` resolution, not a fake's approximation of
either.

Scope note (recorded on nexus-xn3fr): the knowledge-doc half runs with a
registration-only importer here. The real note write (one owner-carrying
request per note, re-import, per-note failure) is
``tests/test_z0o2p18_recovery_import.py``'s territory against the suite's
engine substrate, and the importer's call into the note writer is
seam-pinned by ``tests/catalog/test_recovery_bundle.py``'s
``test_default_import_doc_hands_the_note_to_put_note_and_fires_the_chains``.
Duplicating the full embedding env here would re-prove the chain, not the bundle.

Harness mirrors ``tests/db/test_http_catalog_integration.py`` (hermetic
PG via the bundled binaries, the shaded JAR with Liquibase at boot,
module-scoped, skip when the substrate is absent).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from nexus._install.layout_core import exe_name
from nexus.db.pg_provision import bootstrap_superuser

from tests._child_process import integration_pg_conf, java_available, java_executable, pg_data_tempdir, stop_group
from tests.db._service_fixture import (
    SERVICE_ROLES_SQL,
    pg_bin_dir,
    wait_for_service,
)
from tests.db._service_port import spawn_service_on_own_port
from tests._pg_ctl import pg_ctl_start

pytestmark = pytest.mark.integration

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_JAR = _REPO_ROOT / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"
_PG_BIN = pg_bin_dir()
_INITDB = _PG_BIN / exe_name("initdb")
_PG_CTL = _PG_BIN / exe_name("pg_ctl")
_CREATEDB = _PG_BIN / exe_name("createdb")
_JAVA = java_executable()

_SUBSTRATE_OK = (
    _JAR.exists() and _INITDB.exists() and _PG_CTL.exists()
    # Same java gate as the sibling tests/db suites: without it a box with no JVM
    # booted a cluster and then failed in the service fixture.
    and java_available()
)
if not _SUBSTRATE_OK:
    pytest.skip(
        "engine substrate absent (service jar, PG bundle or java missing)",
        allow_module_level=True,
    )


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _psql(pg: dict, sql: str) -> None:
    subprocess.run(
        [str(_PG_BIN / exe_name("psql")), "-h", "127.0.0.1", "-p", str(pg["port"]),
         "-U", pg["user"], "-d", pg["dbname"], "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True, capture_output=True,
    )


@pytest.fixture(scope="module")
def pg_instance():
    pgdata = pg_data_tempdir("nexus_recovery_inttest_pg_")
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
             "-U", pg_user, "nexusrecoverytest"],
            check=True, capture_output=True,
        )
        pg = {"port": pg_port, "dbname": "nexusrecoverytest", "user": pg_user}
        _psql(pg, SERVICE_ROLES_SQL)
        yield pg
    finally:
        subprocess.run([str(_PG_CTL), "-D", pgdata, "stop", "-m", "immediate"],
                       capture_output=True)
        shutil.rmtree(pgdata, ignore_errors=True)


@pytest.fixture(scope="module")
def service(pg_instance):
    token = "recovery-inttest-bearer-secret"
    pg_jdbc = (
        f"jdbc:postgresql://127.0.0.1:{pg_instance['port']}/{pg_instance['dbname']}"
    )
    env = {
        **os.environ,
        "NX_SERVICE_TOKEN": token,
        "NX_DB_URL": pg_jdbc,
        "NX_DB_USER": "nexus_svc",
        "NX_DB_PASS": "nexus_svc_pass",
        "NX_POOL_SIZE": "3",
        "NX_DB_ADMIN_URL": pg_jdbc,
        "NX_DB_ADMIN_USER": pg_instance["user"],
        "NX_DB_ADMIN_PASS": "",
    }
    env.pop("NX_STORAGE_BACKEND", None)
    env.pop("NX_STORAGE_BACKEND_CATALOG", None)
    proc, svc_log, svc_port = spawn_service_on_own_port([str(_JAVA), "-jar", str(_JAR)], env, timeout=60.0)
    try:
        wait_for_service("127.0.0.1", svc_port, proc=proc, log_path=svc_log, timeout=60.0)
        yield f"http://127.0.0.1:{svc_port}", token
    finally:
        stop_group(proc, grace_s=5)


@pytest.fixture(scope="module")
def cat(service):
    from nexus.catalog.http_catalog_client import HttpCatalogClient

    base_url, token = service
    c = HttpCatalogClient(base_url=base_url, tenant="default", _token=token)
    yield c
    c.close()


class _NoT3:
    """The link-half round-trip needs no T3 — a fetch would be a test bug."""

    def get_by_id(self, collection: str, doc_id: str, *, sensitivity="include"):
        raise AssertionError("T3 must not be touched by the link round-trip")


def _register_import_doc(cat, owner_t):
    """Registration-only importer (see the module docstring's scope note):
    models the chain's catalog-visible outcome — a row carrying the sdp0u
    identity — without the embedding env."""
    from nexus.aspect_readers import uri_for

    def _f(t3, rec: dict) -> None:
        uri = rec["source_uri"] or uri_for(rec["collection"], rec["title"])
        cat.register(
            owner_t, rec["title"], content_type="knowledge",
            physical_collection=rec["collection"], source_uri=uri,
        )
    return _f


def _seed_chunk(pg: dict, tenant: str, collection: str, chash_hex: str, *, dim: int = 768) -> None:
    """RDR-191 manifest-chunk FK: the manifest write 409s unless the chunk
    row exists — mirror test_http_catalog_integration._seed_chunks (zero
    vector; superuser psql bypasses FORCE RLS)."""
    vec = "[" + ",".join(["0"] * dim) + "]"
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
    _psql(pg, (
        "INSERT INTO nexus.catalog_collections "
        "(tenant_id, name, content_type, owner_id, embedding_model, lifecycle_state) "
        f"VALUES ('{tenant}', '{collection}', 'knowledge', 'test-seed', '{model_for_dim}', 'live') "
        "ON CONFLICT DO NOTHING; "
        f"INSERT INTO nexus.chunks (tenant_id, collection, chash, chunk_text, embedding_{dim}, embedding_model, collection_id) "
        f"VALUES ('{tenant}', '{collection}', decode('{chash_hex}', 'hex'), 'seed', '{vec}'::nexus.vector, "
        f"'{model_for_dim}', "
        # RDR-229 P3.1: the chunk carries the registry's collection_id beside the name.
        "(SELECT collection_id FROM nexus.catalog_collections "
        f"WHERE tenant_id = '{tenant}' AND name = '{collection}')) "
        "ON CONFLICT DO NOTHING;"
    ))


def test_reimport_is_idempotent_against_the_real_engine(cat, pg_instance, tmp_path):
    """Design item (3), live: export -> import onto the SAME catalog ->
    zero net growth; the second pass merges every link."""
    from nexus.catalog.recovery_bundle import export_bundle, import_bundle

    # Seed: one store_put-shaped knowledge doc + one file-backed doc + a link.
    know_col = "knowledge__knowledge__bge-base-en-v15-768__v1"
    # register() takes an OWNER TUMBLER PREFIX, not a name — mint the owners
    # first (the store_hook does the same via curator_owner_tumbler_by_name).
    know_owner = cat.register_owner("knowledge", owner_type="curator")
    repo_owner = cat.register_owner("nexus", owner_type="repo")
    # RDR-229 P3.1: a document names a registered collection (the engine refuses one that is not, 422), so
    # both are registered first through this engine's own client, with the fields production derives from the name.
    from nexus.corpus import collection_registration_kwargs

    for name in (know_col, "code__nexus__bge-base-en-v15-768__v1"):
        cat.register_collection(name, **collection_registration_kwargs(name))
    a = cat.register(
        know_owner, "recovery-note-a", content_type="knowledge",
        physical_collection=know_col,
        source_uri="nx-note://knowledge/recovery-note-a",
    )
    b = cat.register(
        repo_owner, "beta.py", content_type="code",
        physical_collection="code__nexus__bge-base-en-v15-768__v1",
        file_path="src/beta.py", source_uri="file:///repo/src/beta.py",
    )
    a_t, b_t = str(a), str(b)
    assert cat.link(a_t, b_t, "cites", "recovery-inttest")

    # The knowledge doc needs a single-row manifest to be exportable —
    # and the manifest FK needs the chunk row to exist first (RDR-191).
    chash = "f" * 64
    _seed_chunk(pg_instance, "default", know_col, chash)
    cat.atomic_manifest_replace(a_t, [{"chash": chash, "position": 0}], collection=know_col)

    class _T3:
        def chunk_rows(self, collection: str, chashes: list[str], *, sensitivity="include") -> dict[str, dict]:
            assert chashes == [chash]
            return {chash: {"id": chash, "content": "note-a body", "tags": "", "category": ""}}

    bundle = tmp_path / "bundle.jsonl"
    summary = export_bundle(cat, _T3(), bundle)
    assert summary.docs_exported == 1
    assert summary.links_exported == 1

    links_before = len(cat.link_query(limit=200))

    s1 = import_bundle(cat, cat, _NoT3(), bundle,
                       import_doc=_register_import_doc(cat, know_owner))
    s2 = import_bundle(cat, cat, _NoT3(), bundle,
                       import_doc=_register_import_doc(cat, know_owner))

    # Real by_source_uri resolution + real duplicate-link merge:
    assert s1.unresolvable_links == []
    assert s2.unresolvable_links == []
    assert s2.links_created == 0, "second import must merge, never create"
    assert s2.links_merged == 1
    links_after = len(cat.link_query(limit=200))
    assert links_after == links_before, "re-import grew the link set"

    # The registration importer reconciled (never duplicated) doc A:
    matches = [
        d for d in cat.all_documents()
        if d.title == "recovery-note-a" and d.physical_collection == know_col
    ]
    assert len(matches) == 1, f"doc duplicated on re-import: {len(matches)} rows"
