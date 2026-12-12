# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: engine
# guards: nexus-h29w1; src/nexus/db/http_vector_client.py,service/src/main/java/dev/nexus/service/http/VectorHandler.java
# class: U
"""nexus-h29w1 — Behavioural cross-boundary write-seam CI gate.

Audit finding F1: no single CI gate exercises BOTH halves of a write-seam diff.
The Python suite (ci.yml) deselects integration tests; service-ci.yml fires only
on ``service/**`` paths — so a Python-only change to
``http_vector_client.py:upsert_chunks`` cannot trigger the Java
``VectorHandler``/``PgVectorRepository`` tenant/dedup/quota suite.

This test closes that gap by booting the real service JAR and feeding
>300-record, duplicate-chash, and NUL-bearing inputs through the REAL
``HttpVectorClient.upsert_chunks``, asserting server-side enforcement:

- **Dedup collapse** — in-batch duplicate chash ids collapse server-side
  (``PgVectorRepository.upsertChunksInternal`` seen-HashSet, lines 292-313).
  Result: kept count == unique chash count.
- **ON CONFLICT idempotency** — re-upsert the same chash in a second call
  updates, not duplicates (``ON CONFLICT (tenant_id,collection,chash,embedding_model) DO UPDATE``),
  verified by asserting the refreshed metadata persisted.
- **>300-record round-trip** — a single logical ``upsert_chunks`` call with
  >300 ids traverses whatever client-side batching + server enforcement exists
  without error, and all ids are retrievable.
- **NUL sanitization** — a chunk carrying raw NUL bytes is stored with the NULs
  stripped server-side (``PgVectorRepository.stripNul``), a real pgvector
  write-path transform. (This replaces an earlier oversize test that pinned on
  ``QUOTAS.MAX_DOCUMENT_BYTES``, a ChromaDB-Cloud quota inapplicable to the
  pgvector path — see nexus-57dh4.)

Fixture strategy: Docker pgvector/pgvector:pg17 (works on ubuntu-latest CI and
on any local machine with Docker).  Homebrew PG fallback is intentionally NOT
implemented here — the docker path works everywhere the CI runner does, and the
job is path-gated so it only runs when relevant files change.

Prerequisites:
  - ``service/target/nexus-service-1.0-SNAPSHOT.jar`` built and fresh.
  - Docker available and ``pgvector/pgvector:pg17`` pullable.
  - Java (>= 25) on PATH or JAVA_HOME set.
  - No VOYAGE_API_KEY needed (service runs in LOCAL/ONNX mode).

Run locally:
    scripts/build-gate-jar.sh          # NOT `mvn package`: this suite needs a
                                       # release_version-stamped jar (nexus-ao29z)
    uv run pytest tests/db/test_write_seam_gate_integration.py \\
        -o addopts="" -m integration -v -s

Non-vacuity guarantee:
    - The ``_service_jar_freshness`` autouse fixture in conftest.py SKIPS locally
      and FAILS in CI when the JAR is missing/stale.
    - A ``NX_REQUIRE_SERVICE_JAR=1`` env (set by the CI job) overrides the skip
      branch to also FAIL locally — so local scripted runs (e.g. smoke scripts)
      cannot pass vacuously on a missing JAR either.
    - The test itself asserts a concrete count: ``len(all_ids) > 300``.  If the
      fixture cannot connect to the service, ``local_service`` raises and the test
      errors — it does NOT skip silently.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from tests._child_process import java_available, java_executable, stop_group
from tests.db._service_fixture import (
    SERVICE_ROLES_SQL,
    wait_for_service,
)
from tests.db._service_port import spawn_service_on_own_port

# ── Prerequisite detection ────────────────────────────────────────────────────

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_JAR = _REPO_ROOT / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"

_JAVA = java_executable()

_DOCKER = shutil.which("docker")

# JAR check is enforced via the conftest autouse fixture.
# Docker is the only PG path for this test — no Homebrew fallback.
_JAVA_OK = java_available()
_DOCKER_OK = _DOCKER is not None

_ALL_PREREQS = _JAR.exists() and _JAVA_OK and _DOCKER_OK

pytestmark = [
    pytest.mark.integration,
    # nexus-ao29z: this suite constructs a vector client, whose cloud version
    # probe fail-closes on a jar with no release_version — which is every jar a
    # plain `mvn package` produces. Build with scripts/build-gate-jar.sh.
    pytest.mark.needs_stamped_jar,
    pytest.mark.skipif(
        not _ALL_PREREQS,
        reason=(
            "skipped: missing jar, java, or docker "
            f"(jar={_JAR.exists()}, java={_JAVA_OK}, docker={_DOCKER_OK})"
        ),
    ),
]

# ── Helpers ───────────────────────────────────────────────────────────────────


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_tcp(host: str, port: int, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.2)
    raise TimeoutError(f"port {port} on {host} not reachable after {timeout}s")


def _stop_service(proc: subprocess.Popen) -> None:
    stop_group(proc, grace_s=8)


def _chunk_id(text: str) -> str:
    """The canonical FULL sha256 hexdigest (RDR-180) — delegates to the REAL
    producer derivation so this gate can never drift from it again (the
    retired [:32] form went red against the cohort engine's strict 64-hex
    write boundary the moment the source-tree JAR flipped, 2026-07-19)."""
    from nexus.chunk_identity import chunk_id

    return chunk_id(text)


# ── Module-scoped Docker pgvector fixture ─────────────────────────────────────

# One name per process (nexus-e5zsd): each xdist worker that draws a test from this module runs the
# module fixture in its own process, and a shared name let one worker's pre-clean ``docker rm -f`` kill
# another worker's live container.
_CONTAINER_NAME = f"nexus_write_seam_gate_pg17_{os.environ.get('PYTEST_XDIST_WORKER', 'main')}_{os.getpid()}"


@pytest.fixture(scope="module")
def pg_instance():
    """Throwaway pgvector/pgvector:pg17 container.

    Uses docker run in detached mode, waits for pg_isready, then yields
    connection params.  The container is force-removed on teardown.
    """
    pg_port = _free_port()
    pg_user = "nexus_test"
    pg_pass = "nexus_test_pass"
    pg_db = "nexus_seam_gate"

    subprocess.run(
        ["docker", "rm", "-f", _CONTAINER_NAME],
        capture_output=True,
    )
    subprocess.run(
        [
            "docker", "run", "-d",
            "--name", _CONTAINER_NAME,
            "-e", f"POSTGRES_DB={pg_db}",
            "-e", f"POSTGRES_USER={pg_user}",
            "-e", f"POSTGRES_PASSWORD={pg_pass}",
            "-p", f"{pg_port}:5432",
            # nexus-szyun: PGDATA on a capped tmpfs, as the Java suites do (PgContainerHelper.PGDATA), so a
            # throwaway cluster never writes WAL to the docker data-root of whatever host runs this.
            "--tmpfs", "/var/lib/postgresql/data:rw,size=2g",
            "pgvector/pgvector:pg17",
        ],
        check=True, capture_output=True,
    )

    # Wait for PG to accept connections
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        result = subprocess.run(
            [
                "docker", "exec", _CONTAINER_NAME,
                "pg_isready", "-U", pg_user, "-d", pg_db,
            ],
            capture_output=True,
        )
        if result.returncode == 0:
            break
        time.sleep(0.5)
    else:
        logs = subprocess.run(
            ["docker", "logs", _CONTAINER_NAME],
            capture_output=True, text=True,
        )
        subprocess.run(["docker", "rm", "-f", _CONTAINER_NAME], capture_output=True)
        raise RuntimeError(
            f"pgvector container never became ready:\n{logs.stdout}\n{logs.stderr}"
        )

    # Create nexus_svc role (required by Liquibase grants-nexus-svc.xml,
    # runAlways=true). RETRY LOOP, not a fixed sleep: the postgres image's
    # entrypoint boots a TEMPORARY server for initdb, shuts it down
    # ("FATAL: the database system is shutting down"), then starts the real
    # one — and pg_isready can succeed against the temporary server, so a
    # psql issued in that window dies with exactly that FATAL. The prior
    # `time.sleep(1.0)` band-aid lost on a loaded machine (4/4 module setups
    # failed during the 6.3.0 release gate, reproducibly).
    psql_deadline = time.monotonic() + 60.0
    while True:
        try:
            _run_psql_in_container(pg_user, pg_db, SERVICE_ROLES_SQL)
            break
        except RuntimeError:
            if time.monotonic() >= psql_deadline:
                logs = subprocess.run(
                    ["docker", "logs", _CONTAINER_NAME],
                    capture_output=True, text=True,
                )
                subprocess.run(["docker", "rm", "-f", _CONTAINER_NAME], capture_output=True)
                raise RuntimeError(
                    "role-creation psql never succeeded (PG init-restart window "
                    f"did not close within 60s):\n{logs.stdout[-2000:]}\n{logs.stderr[-2000:]}"
                ) from None
            time.sleep(1.0)

    pg = {
        "host": "127.0.0.1",
        "port": pg_port,
        "dbname": pg_db,
        "user": pg_user,
        "password": pg_pass,
    }

    yield pg

    subprocess.run(["docker", "rm", "-f", _CONTAINER_NAME], capture_output=True)


def _run_psql_in_container(pg_user: str, pg_db: str, sql: str) -> None:
    """Execute SQL inside the running container as the superuser."""
    result = subprocess.run(
        [
            "docker", "exec", "-i", _CONTAINER_NAME,
            "psql", "-U", pg_user, "-d", pg_db,
            "-v", "ON_ERROR_STOP=1", "-c", sql,
        ],
        capture_output=True, text=True, encoding="utf-8",
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Container psql failed (rc={result.returncode}):\n"
            f"stdout={result.stdout}\nstderr={result.stderr}"
        )


def _psql_out_in_container(pg_user: str, pg_db: str, sql: str, *, stdin: str | None = None) -> str:
    """Run SQL in the container as the superuser and return its stdout (-A -t)."""
    args = ["docker", "exec", "-i", _CONTAINER_NAME, "psql", "-U", pg_user, "-d", pg_db,
            "-v", "ON_ERROR_STOP=1", "-A", "-t"]
    args += ["-f", "-"] if stdin is not None else ["-c", sql]
    result = subprocess.run(args, input=stdin, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"Container psql failed (rc={result.returncode}):\n"
            f"stdout={result.stdout}\nstderr={result.stderr}"
        )
    return result.stdout.strip()


def _seed_owned_chunks(
    pg: dict, collection: str, ids: list[str], seed_text: str = "seed placeholder",
    metadatas: list[dict] | None = None,
) -> None:
    """Give *ids* an existing, OWNED chunk row in *collection* (RDR-223 P3.1).

    From Phase 3 the engine refuses a first write to upsert-chunks for a chash
    with no live manifest row, so a test of that route's server-side behaviour
    can no longer start from an empty collection. This builds the precondition
    the route still accepts: the collection registered through the client (as
    the route's own first write would), one chunk row per id inserted as the
    container superuser with a stub text and a zero vector, and a live catalog
    owner for them. The test then drives the route with
    ``force_re_embed=True`` so the write takes the full embed + ``ON CONFLICT DO
    UPDATE`` path rather than the metadata-only branch an existing chash gets.
    """
    from nexus.corpus import ensure_collection_registered
    from tests._catalog_fixture_ops import give_chunks_a_live_owner

    ensure_collection_registered(collection)
    tenant = _psql_out_in_container(
        pg["user"], pg["dbname"],
        f"SELECT tenant_id FROM nexus.catalog_collections WHERE name = '{collection}'",
    )
    assert tenant, f"{collection!r} was not registered"
    from tests._chunk_seed import chunks_insert_sql

    metas = metadatas or [{} for _ in ids]
    _psql_out_in_container(
        pg["user"], pg["dbname"], "",
        stdin=chunks_insert_sql(
            tenant, collection, ids, [seed_text] * len(ids), metas, [[0.0] * 768 for _ in ids],
        ),
    )
    give_chunks_a_live_owner(collection, ids)


def _stored_texts(pg: dict, collection: str) -> list[str]:
    out = _psql_out_in_container(
        pg["user"], pg["dbname"],
        f"SELECT chunk_text FROM nexus.chunks WHERE collection = '{collection}' ORDER BY chunk_text",
    )
    return out.splitlines()


# ── Module-scoped service fixture ─────────────────────────────────────────────


@pytest.fixture(scope="module")
def local_service(pg_instance: dict):
    """Java service in LOCAL mode (ONNX embedder, no Voyage key).

    Yields ``(base_url, token)`` after the HTTP port is reachable.
    """
    token = "write-seam-gate-token"

    pg = pg_instance
    pg_jdbc = (
        f"jdbc:postgresql://{pg['host']}:{pg['port']}/{pg['dbname']}"
    )

    # App pool: nexus_svc (NOSUPERUSER NOBYPASSRLS) — Liquibase wires DML grants.
    # Migration pool: container superuser (pg['user']) — has DDL rights.
    env = {
        **os.environ,
        "NX_SERVICE_TOKEN": token,
        "NX_DB_URL": pg_jdbc,
        "NX_DB_USER": "nexus_svc",
        "NX_DB_PASS": "nexus_svc_pass",
        "NX_POOL_SIZE": "2",
        "NX_DB_ADMIN_URL": pg_jdbc,
        "NX_DB_ADMIN_USER": pg["user"],
        "NX_DB_ADMIN_PASS": pg["password"],
        "NX_CHROMA_MODE": "local",
        "NX_CHROMA_PATH": tempfile.mkdtemp(prefix="seam-gate-chroma-"),
    }
    # Force ONNX / local mode — no Voyage billing
    env.pop("NX_VOYAGE_API_KEY", None)
    env.pop("VOYAGE_API_KEY", None)
    env.pop("NX_STORAGE_BACKEND", None)

    # nexus-lom9g: FILE-backed output via the shared primitive; the old
    # stdout=PIPE/stderr=PIPE form wedged the service once 64KB of Logback
    # output accumulated before the port bound (nexus-j0nec).
    proc, _svc_log, svc_port = spawn_service_on_own_port([str(_JAVA), "-jar", str(_JAR)], env, timeout=90.0)
    try:
        wait_for_service("127.0.0.1", svc_port, proc=proc, log_path=_svc_log, timeout=90.0)
        yield f"http://127.0.0.1:{svc_port}", token
    finally:
        _stop_service(proc)
        chroma_path = env.get("NX_CHROMA_PATH", "")
        if chroma_path and Path(chroma_path).exists():
            shutil.rmtree(chroma_path, ignore_errors=True)


# ── Integration tests ─────────────────────────────────────────────────────────


# Collection uses bge-base-en-v15-768 (the ONNX local embedder) — same as seam_b.
_COLLECTION = "knowledge__seam-gate-dedup__bge-base-en-v15-768__v1"


def _make_chunks(n: int, prefix: str = "chunk") -> tuple[list[str], list[str]]:
    """Generate *n* unique (ids, documents) pairs."""
    docs = [f"{prefix}_doc_{i:04d}: unique content for chunk index {i}" for i in range(n)]
    ids = [_chunk_id(d) for d in docs]
    return ids, docs


def test_over_300_record_upsert_round_trip(
    local_service: tuple[str, str],
    pg_instance: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A single logical upsert_chunks call with >300 ids completes without error
    and all ids are retrievable from the server.

    The client's ``upsert_chunks`` sends a SINGLE POST to ``/v1/vectors/upsert-chunks``
    (line 545 in http_vector_client.py — no client-side batching on this path, unlike
    ``update_chunks`` which batches at 300).  The server's ``PgVectorRepository``
    handles the full batch in one transaction.  This test proves the seam is
    end-to-end functional, not just signature-compatible.
    """
    from nexus.db.http_vector_client import (
        get_http_vector_client,
        reset_http_vector_client_for_tests,
    )

    base_url, token = local_service
    monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
    monkeypatch.setenv("NX_SERVICE_URL", base_url)
    monkeypatch.setenv("NX_SERVICE_TOKEN", token)
    # RDR-204 (nexus-f5wwx): the client registers the collection before the
    # first write with the model effective_embedding_model_for_writes
    # derives, and NX_SERVICE_URL alone reads as managed mode, which names
    # voyage-context-3 for knowledge. The engine under test is ONNX local
    # (profile bge-base-en-v15-768), so the client must be local too.
    monkeypatch.setenv("NX_LOCAL", "1")
    monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    reset_http_vector_client_for_tests()

    client = get_http_vector_client()
    n = 350  # > 300 = MAX_RECORDS_PER_WRITE
    all_ids, all_docs = _make_chunks(n, prefix="over300")

    assert len(all_ids) > 300, "precondition: must test with >300 ids"

    # RDR-223 P3.1: the collection starts with the 350 rows owned (stub text), so
    # the >300 write below is one the engine keeps accepting once ownerless
    # writes are refused; force_re_embed sends every id down the embed + ON
    # CONFLICT DO UPDATE path, which is the seam under test.
    _seed_owned_chunks(pg_instance, _COLLECTION, all_ids)

    # Should not raise — the server must accept the full batch
    client.upsert_chunks(_COLLECTION, all_ids, all_docs, force_re_embed=True)

    # Verify round-trip: existing_ids must see ALL upserted chunks
    found = client.existing_ids(_COLLECTION, all_ids)
    assert found == set(all_ids), (
        f"Server did not store all {n} chunks. "
        f"Missing {len(set(all_ids) - found)} of {n}. "
        "This is the signature-parity-not-behaviour-parity failure class."
    )
    # Non-vacuity: the seed held a placeholder, so the write really replaced the
    # text of all 350 rows in that one call.
    assert _stored_texts(pg_instance, _COLLECTION) == sorted(all_docs)


def test_duplicate_chash_dedup_collapse(
    local_service: tuple[str, str],
    pg_instance: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Server-side dedup collapses duplicate chash ids within a single upsert call.

    ``PgVectorRepository.upsertChunksInternal`` builds a ``seen`` HashSet and
    removes duplicates before embed+write (lines 292-313, Java source).  This test
    sends a batch where the same 10 unique chash ids each appear 5 times (50 total
    records in the request) and asserts:
      - No error from the server.
      - The stored count equals the UNIQUE chash count (10), not the raw count (50).
    """
    from nexus.db.http_vector_client import (
        get_http_vector_client,
        reset_http_vector_client_for_tests,
    )

    base_url, token = local_service
    monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
    monkeypatch.setenv("NX_SERVICE_URL", base_url)
    monkeypatch.setenv("NX_SERVICE_TOKEN", token)
    # RDR-204 (nexus-f5wwx): the client registers the collection before the
    # first write with the model effective_embedding_model_for_writes
    # derives, and NX_SERVICE_URL alone reads as managed mode, which names
    # voyage-context-3 for knowledge. The engine under test is ONNX local
    # (profile bge-base-en-v15-768), so the client must be local too.
    monkeypatch.setenv("NX_LOCAL", "1")
    monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    reset_http_vector_client_for_tests()

    client = get_http_vector_client()

    # 10 unique chunks, each repeated 5 times
    unique_ids, unique_docs = _make_chunks(10, prefix="dedup_gate")
    dup_ids = unique_ids * 5   # 50 ids, 10 unique
    dup_docs = unique_docs * 5

    assert len(dup_ids) == 50
    assert len(set(dup_ids)) == 10

    coll = "knowledge__seam-gate-dedup2__bge-base-en-v15-768__v1"

    # RDR-223 P3.1: start from 10 owned rows (see the >300 test); the duplicated
    # batch below then takes the embed + ON CONFLICT path via force_re_embed.
    _seed_owned_chunks(pg_instance, coll, unique_ids)

    # Server must not error on duplicate chash ids in one batch
    client.upsert_chunks(coll, dup_ids, dup_docs, force_re_embed=True)

    # Stored count == unique chash count (server dedup collapsed duplicates)
    found = client.existing_ids(coll, dup_ids)
    assert found == set(unique_ids), (
        f"Server dedup failed: expected {len(unique_ids)} unique stored chunks, "
        f"found {len(found)}. "
        "PgVectorRepository.upsertChunksInternal HashSet dedup not working across wire."
    )
    assert _stored_texts(pg_instance, coll) == sorted(unique_docs), (
        "the 50-record batch must leave exactly the 10 unique rows, each rewritten"
    )


def test_on_conflict_idempotency(
    local_service: tuple[str, str],
    pg_instance: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-upserting the same chash with updated metadata updates the row, not duplicates.

    Exercises ``ON CONFLICT (tenant_id, collection, chash, embedding_model) DO UPDATE SET
    chunk_text/embedding/metadata`` (lines 385-388, PgVectorRepository.java).
    """
    from nexus.db.http_vector_client import (
        get_http_vector_client,
        reset_http_vector_client_for_tests,
    )

    base_url, token = local_service
    monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
    monkeypatch.setenv("NX_SERVICE_URL", base_url)
    monkeypatch.setenv("NX_SERVICE_TOKEN", token)
    # RDR-204 (nexus-f5wwx): the client registers the collection before the
    # first write with the model effective_embedding_model_for_writes
    # derives, and NX_SERVICE_URL alone reads as managed mode, which names
    # voyage-context-3 for knowledge. The engine under test is ONNX local
    # (profile bge-base-en-v15-768), so the client must be local too.
    monkeypatch.setenv("NX_LOCAL", "1")
    monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    reset_http_vector_client_for_tests()

    client = get_http_vector_client()
    coll = "knowledge__seam-gate-conflict__bge-base-en-v15-768__v1"

    # First write: RDR-223 P3.1 seeds the 5 rows (owned, v1 metadata) instead of
    # sending them through upsert-chunks, which refuses an ownerless first write.
    ids, docs = _make_chunks(5, prefix="conflict_gate")
    # RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the engine's chunk-key check admits the CHUNK keys only from a
    # route, so the metadata that changes between the writes is embedding_model: absent from the seeded
    # rows (substrate SQL), named by the re-upsert.
    model = "bge-base-en-v15-768"
    metas_v1 = [{"chunk_text_hash": chash} for chash in ids]
    _seed_owned_chunks(pg_instance, coll, ids, metadatas=metas_v1)

    # Confirm all 5 are present
    found_after_first = client.existing_ids(coll, ids)
    assert found_after_first == set(ids), "First upsert did not store all 5 chunks"

    # Re-upsert same chash ids with updated metadata
    seeded = client.get_by_id(coll, ids[0], sensitivity="include")
    assert seeded is not None and "embedding_model" not in seeded, "the seed lacks the key the re-upsert names"
    metas_v2 = [{"chunk_text_hash": chash, "embedding_model": model} for chash in ids]
    client.upsert_chunks(coll, ids, docs, metadatas=metas_v2)

    # Count must still be exactly 5 (no duplicates created)
    found_after_second = client.existing_ids(coll, ids)
    assert found_after_second == set(ids), (
        f"After re-upsert: expected same 5 chunks, got {len(found_after_second)}. "
        "ON CONFLICT DO UPDATE produced a duplicate instead of updating the row."
    )

    # Metadata refresh: the stored chunk must now carry the v2 metadata. The rows
    # are owned (seeded above), so get_by_id (live(c)-gated) sees them.
    entry = client.get_by_id(coll, ids[0], sensitivity="include")
    assert entry is not None, "get_by_id returned None for a just-upserted chunk"
    # The content field carries the chunk text (flat T3Database shape)
    assert "conflict_gate" in entry.get("content", ""), (
        f"get_by_id returned unexpected content: {entry}"
    )
    # S2 (nexus-h29w1 critic): assert the metadata was actually UPDATED, not
    # merely left intact. get_by_id returns a FLAT dict (id + content + all
    # metadata fields top-level — see http_vector_client.get_by_id docstring),
    # so the embedding_model key is top-level, not nested under "metadata". Without
    # this, ON CONFLICT DO NOTHING would satisfy the test identically to
    # DO UPDATE — the assertion below is what proves the UPDATE branch fired.
    assert entry.get("embedding_model") == model, (
        f"ON CONFLICT did not refresh metadata: expected embedding_model={model!r} after "
        f"re-upsert, got {entry.get('embedding_model')!r}. The DO UPDATE SET metadata "
        "branch did not fire (or behaved as DO NOTHING)."
    )


def test_nul_bytes_sanitized_server_side(
    local_service: tuple[str, str],
    pg_instance: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chunk containing NUL bytes is stored with the NULs stripped by the server.

    S1 (nexus-h29w1 critic): the previous slot tested ``QUOTAS.MAX_DOCUMENT_BYTES``
    (16 384), a ChromaDB-Cloud free-tier quota that does NOT apply to the pgvector
    write path (nexus-57dh4 — ``chroma_quotas.py`` is scoped to the retired Chroma
    migration read-source only). That made the slot a permanent XFAIL and
    reintroduced the exact cargo-cult constant 57dh4 was filed to remove.

    This replacement exercises a REAL pgvector server-side write-path transform:
    Postgres ``text`` rejects raw NUL bytes, so ``PgVectorRepository.stripNul``
    removes them before bind (``event=upsert_nul_sanitized``). The chunk's chash
    (natural id) is computed client-side from the ORIGINAL text and is never
    recomputed from the sanitized text, so we upsert under that id and read back
    the NUL-stripped content. A definite outcome on the live backend — no Chroma
    constant, no xfail.
    """
    from nexus.db.http_vector_client import (
        get_http_vector_client,
        reset_http_vector_client_for_tests,
    )

    base_url, token = local_service
    monkeypatch.setenv("NX_STORAGE_BACKEND_VECTORS", "service")
    monkeypatch.setenv("NX_SERVICE_URL", base_url)
    monkeypatch.setenv("NX_SERVICE_TOKEN", token)
    # RDR-204 (nexus-f5wwx): the client registers the collection before the
    # first write with the model effective_embedding_model_for_writes
    # derives, and NX_SERVICE_URL alone reads as managed mode, which names
    # voyage-context-3 for knowledge. The engine under test is ONNX local
    # (profile bge-base-en-v15-768), so the client must be local too.
    monkeypatch.setenv("NX_LOCAL", "1")
    monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    reset_http_vector_client_for_tests()

    client = get_http_vector_client()
    coll = "knowledge__seam-gate-nul__bge-base-en-v15-768__v1"

    nul_text = "seam_gate_nul\x00\x00payload\x00tail"
    clean_text = "seam_gate_nulpayloadtail"
    assert "\x00" not in clean_text
    # chash is derived from the original (NUL-bearing) text — server stores the
    # sanitized text under this same id (the chash is not recomputed).
    chunk_id = _chunk_id(nul_text)

    # RDR-223 P3.1: an owned placeholder row under that chash (the route refuses
    # an ownerless first write); force_re_embed sends the NUL-bearing text down
    # the insert path where stripNul runs, replacing the placeholder.
    _seed_owned_chunks(pg_instance, coll, [chunk_id])

    # Must NOT raise: a raw NUL would crash a naive text bind; the server's
    # stripNul is what lets this round-trip succeed at all.
    client.upsert_chunks(coll, [chunk_id], [nul_text], force_re_embed=True)

    found = client.existing_ids(coll, [chunk_id])
    assert found == {chunk_id}, "NUL-bearing chunk was not stored under its chash"

    entry = client.get_by_id(coll, chunk_id, sensitivity="include")
    assert entry is not None, "get_by_id returned None for the NUL-sanitized chunk"
    stored = entry.get("content", "")
    assert "\x00" not in stored, (
        f"server did not strip NUL bytes from stored chunk text: {stored!r}"
    )
    assert stored == clean_text, (
        f"expected NUL-stripped text {clean_text!r}, got {stored!r}"
    )
