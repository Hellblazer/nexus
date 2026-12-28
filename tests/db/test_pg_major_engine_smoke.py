# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise pre-admission version, catalog and vector probes on real PostgreSQL 19.

The stamped gate jar creates the schema on a disposable target and seeds a collection.
Both processes stop before the smoke hook runs, just as they are stopped after validation
in the upgrade. Missing binaries, a missing version stamp, or zero searches fail the test.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import httpx
import pytest

from nexus.bounded_subprocess import run_bounded
from nexus.catalog.http_catalog_client import HttpCatalogClient
from nexus.db import pg_provision as pp
from nexus.db.pg_upgrade import validate as v
from nexus.db.pg_upgrade.engine_smoke import smoke_private
from nexus.db.pg_upgrade.private_server import PrivateServer, PsqlRunner
from tests._child_process import integration_pg_conf, java_executable, kill_group
from tests._chunk_seed import chunks_insert_sql
from tests.db._service_fixture import (
    _SERVICE_JAR,
    SERVICE_ROLES_SQL,
    jar_argv,
    wait_for_service,
)
from tests.db._service_port import free_port_below_ephemeral, spawn_service_on_own_port
from tests.db.test_pg_major_validate_live import _bins

pytestmark = pytest.mark.integration

_PASSWORD = "pg19-smoke-admin-password"
_TOKEN = "pg19-smoke-test-token"
_COLLECTION = "knowledge__1-1__bge-base-en-v15-768__v1"
_TEXT = "A restored knowledge collection with a searchable vector."


def _seed_target(
    bins: pp.PgBinaries, pgdata: Path, workdir: Path, credentials: dict[str, str],
) -> tuple[str, v.SourceManifest]:
    """Use the engine's actual migration and collection registration before placing a deterministic vector."""
    pwfile = workdir / "pwfile"
    pwfile.write_text(credentials["NX_DB_ADMIN_PASS"] + "\n", encoding="utf-8")
    argv = pp._initdb_argv(
        bins, pgdata, credentials["NX_DB_ADMIN_USER"], auth="scram-sha-256", pwfile=str(pwfile),
    )
    done = run_bounded(argv, env=pp._bundle_lib_env(argv, None), timeout=180)
    assert done.returncode == 0, done.stderr
    with (pgdata / "postgresql.conf").open("a", encoding="utf-8") as conf:
        conf.write("\n" + integration_pg_conf(str(pgdata)))

    with PrivateServer(bins, pgdata, workdir / "seed-pg") as pg:
        runner = PsqlRunner(
            bins.psql, port=pg.port, user=credentials["NX_DB_ADMIN_USER"], password=_PASSWORD,
        )
        runner.execute("postgres", "CREATE DATABASE nexus")
        runner.execute("nexus", SERVICE_ROLES_SQL)
        jdbc_url = f"jdbc:postgresql://127.0.0.1:{pg.port}/nexus"
        env = {
            **{key: val for key, val in os.environ.items() if not key.startswith("NX_")},
            **{key: os.environ[key] for key in ("NX_ONNX_MODEL_DIR", "NX_ORT_NATIVE_DIR") if key in os.environ},
            **credentials,
            "NX_DB_URL": jdbc_url,
            "NX_DB_ADMIN_URL": jdbc_url,
            "NX_SERVICE_BIND": "127.0.0.1",
            "NX_POOL_SIZE": "4",
        }
        proc, log, port = spawn_service_on_own_port(
            jar_argv(java_executable(), _SERVICE_JAR), env, log_dir=workdir / "seed-engine", timeout=180,
        )
        try:
            wait_for_service("127.0.0.1", port, proc=proc, log_path=log)
            url = f"http://127.0.0.1:{port}"
            version = httpx.get(f"{url}/version", timeout=10, trust_env=False).raise_for_status().json()["release_version"]
            assert isinstance(version, str) and version, "build the stamped engine with scripts/build-gate-jar.sh"
            catalog = HttpCatalogClient(base_url=url, tenant="default", _token=_TOKEN)
            try:
                # Run the first-request sweep before registering a collection without chunks.
                catalog.list_collections()
                catalog.register_collection(
                    _COLLECTION, content_type="knowledge", owner_id="1.1",
                    embedding_model="bge-base-en-v15-768", model_version="v1",
                )
                doc = catalog.register(
                    "1.1", "PG19 smoke document", content_type="knowledge", author="migration-test",
                    corpus="pg19-smoke", physical_collection=_COLLECTION, source_uri="file:///pg19/seed.md",
                )
                chash = hashlib.sha256(_TEXT.encode()).hexdigest()
                runner.execute("nexus", chunks_insert_sql(
                    "default", _COLLECTION, [chash], [_TEXT], [{}], [[1.0] + [0.0] * 767],
                ))
                # Only chunks with a live document owner count toward serving stats.
                catalog.write_manifest(str(doc), [{"position": 0, "chash": chash}], collection=_COLLECTION)
            finally:
                catalog.close()
        finally:
            kill_group(proc)
        return version, v.take_manifest(runner)


def test_smoke_searches_seeded_pg19_collection_and_stops_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _SERVICE_JAR.is_file(), "build the stamped engine with scripts/build-gate-jar.sh"
    bins = _bins()
    pgdata = tmp_path / "postgres.next"
    old_port = free_port_below_ephemeral()
    credentials = {
        "PG_DATA": str(tmp_path / "postgres"),
        "PG_PORT": str(old_port),
        "NX_DB_ADMIN_USER": pp.bootstrap_superuser(),
        "NX_DB_ADMIN_PASS": _PASSWORD,
        "NX_DB_USER": "nexus_svc",
        "NX_DB_PASS": "nexus_svc_pass",
        "NX_SERVICE_TOKEN": _TOKEN,
        pp.SUPERUSER_PASS_KEY: _PASSWORD,
    }
    # The engine the smoke launches is the one a supervisor would: the jar through its own opt-in, no Voyage key.
    for name in ("NX_VOYAGE_API_KEY", "VOYAGE_API_KEY", "NX_SERVICE_TOKEN", "NEXUS_SERVICE_BIN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "config"))
    version, manifest = _seed_target(bins, pgdata, tmp_path, credentials)
    assert (pgdata / "PG_VERSION").read_text().strip() == "19"
    monkeypatch.setenv("NEXUS_SERVICE_JAR", str(_SERVICE_JAR))
    monkeypatch.setenv("JAVA_HOME", str(Path(java_executable()).resolve().parent.parent))
    verdict = v.validate_target(
        bins, pgdata, manifest, user=credentials["NX_DB_ADMIN_USER"], password=_PASSWORD,
        workdir=tmp_path / "validate",
    )
    assert verdict.ok, verdict.failures

    groups = smoke_private(
        bins, pgdata, credentials=credentials, workdir=tmp_path / "smoke", avoid_ports={old_port},
        config_dir=tmp_path / "config", expected_version=version, validation=(manifest, verdict),
    )

    assert groups.searched == ("bge-base-en-v15-768",)
    assert not groups.omitted
    assert not (pgdata / "postmaster.pid").exists()
    [log] = (tmp_path / "smoke").glob("engine-*.log")
    booted = log.read_text(encoding="utf-8", errors="replace")
    assert "event=reaper_not_scheduled" in booted and "event=reaper_scheduled" not in booted

    # A bad release must stop both services too. Reusing this data directory
    # also proves the successful check didn't leave its private engine running.
    with pytest.raises(RuntimeError, match="pinned version"):
        smoke_private(
            bins, pgdata, credentials=credentials, workdir=tmp_path / "wrong-version",
            avoid_ports={old_port}, config_dir=tmp_path / "config", expected_version=version + "-unexpected",
            validation=(manifest, verdict),
        )
    assert not (pgdata / "postmaster.pid").exists()
    assert not (tmp_path / "postgres").exists()
