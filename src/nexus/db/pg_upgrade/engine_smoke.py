# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check the private PG19 copy before cutover and the local service after it.

The private engine runs normal schema migration. It must only see the
candidate's database URLs and must never publish a discovery lease.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

from nexus.daemon.storage_service_daemon import _resolve_java_executable
from nexus.db import pg_provision as pp
from nexus.db.onnx_model_root import service_onnx_models_root
from nexus.db.pg_upgrade.engine_requests import SmokeResult, check_engine
from nexus.db.pg_upgrade.private_server import PrivateServer, PsqlRunner, QueryRunner
from nexus.db.pg_upgrade.validate import SourceManifest, ValidationVerdict

_REQUIRED: tuple[str, ...] = (
    "NX_DB_USER", "NX_DB_PASS", "NX_DB_ADMIN_USER", "NX_DB_ADMIN_PASS", "NX_SERVICE_TOKEN",
)
_BIND_SECONDS: int = 180


def _wait_for_port(child: subprocess.Popen[bytes], port_file: Path, log: Path) -> int:
    deadline = time.monotonic() + _BIND_SECONDS
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f"private engine exited before binding (exit {child.returncode}). Log {log}")
        try:
            value = port_file.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            time.sleep(0.1)
            continue
        if value.isdecimal() and 0 < int(value) <= 65535:
            return int(value)
        raise RuntimeError("invalid private engine port file")
    raise RuntimeError(f"private engine did not bind within {_BIND_SECONDS}s. Log {log}")


def _stop(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)


def _engine_env(
    credentials: Mapping[str, str], pgdata: Path, db_port: int, scratch: Path,
) -> dict[str, str]:
    env = {k: os.environ[k] for k in ("PATH", "JAVA_HOME", "LANG", "HOME", "LC_ALL") if k in os.environ}
    env.update({k: credentials[k] for k in _REQUIRED})
    jdbc = f"jdbc:postgresql://127.0.0.1:{db_port}/{pp.NEXUS_DB_NAME}"
    env.update(
        NX_DB_URL=jdbc, NX_DB_ADMIN_URL=jdbc, NX_PG_DATA_DIR=str(pgdata),
        NX_SERVICE_BIND="127.0.0.1", NX_SERVICE_PORT="0", NX_SERVICE_PORT_FILE=str(scratch / "port"),
        NX_SERVICE_PARENT_DEATH_EXIT="1", NX_ONNX_MODEL_DIR=str(service_onnx_models_root().absolute()),
        NX_ORT_NATIVE_DIR=str(scratch / "ort"), NX_EMBED_PROFILE="bge", NX_OWNERLESS_WRITE_MODE="enforce",
        NX_CHUNK_KEY_CHECK_MODE="log-only", TMPDIR=str(scratch),
    )
    return env


def _command(engine: Path, scratch: Path) -> list[str]:
    flags = ["-Duser.timezone=UTC", "-Djava.net.preferIPv4Stack=true", f"-Djava.io.tmpdir={scratch}"]
    if engine.suffix == ".jar":
        return [_resolve_java_executable(), *flags, "-jar", str(engine.absolute())]
    return [str(engine.absolute()), *flags]


def _require_major(data: Path, major: int) -> None:
    if data.is_symlink() or (data / "PG_VERSION").read_text(encoding="ascii").strip() != str(major):
        raise RuntimeError(f"expected a local PostgreSQL {major} data directory")


def smoke_private(
    bins: pp.PgBinaries, pgdata: Path, *, credentials: Mapping[str, str], engine: Path, expected_version: str,
    workdir: Path, avoid_ports: Iterable[int] = (),
    validation: tuple[SourceManifest, ValidationVerdict] | None = None,
) -> SmokeResult:
    """Start the staged copy, check it through the pinned engine, stop both. Raises on any failure."""
    source = Path(credentials["PG_DATA"])
    if not source.is_absolute() or pgdata != source.with_name(source.name + ".next"):
        raise RuntimeError("private engine requires the staged PG_DATA.next directory")
    _require_major(pgdata, 19)
    if not expected_version or any(not credentials.get(key) for key in _REQUIRED):
        raise RuntimeError("missing engine version or provisioned database credentials")
    if validation is not None and not validation[1].ok:
        raise RuntimeError("cannot boot a private engine after failed target validation")
    avoid = {*avoid_ports, int(credentials["PG_PORT"])}
    workdir = workdir.absolute()
    workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with PrivateServer(bins, pgdata, workdir, avoid_ports=avoid) as pg:
        if pg.port in avoid:
            raise RuntimeError("private PostgreSQL port overlaps a reserved endpoint")
        sql_groups: frozenset[str] = frozenset()
        if validation is not None:
            runner = PsqlRunner(bins.psql, port=pg.port, user=pp.bootstrap_superuser(),
                                password=credentials[pp.SUPERUSER_PASS_KEY])
            sql_groups = verified_sql_groups(*validation, runner)
        with tempfile.TemporaryDirectory(prefix="smoke-", dir=workdir) as tmp:
            scratch = Path(tmp)
            env = _engine_env(credentials, pgdata, pg.port, scratch)
            with tempfile.NamedTemporaryFile(prefix="engine-", suffix=".log", dir=workdir, delete=False) as log:
                child = subprocess.Popen(
                    _command(engine, scratch), cwd=scratch, env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                )
                try:
                    port = _wait_for_port(child, scratch / "port", Path(log.name))
                    result = check_engine(port, expected_version=expected_version,
                                          token=env["NX_SERVICE_TOKEN"], sql_groups=sql_groups)
                    if child.poll() is not None:
                        raise RuntimeError("private engine exited during the service check")
                    return result
                finally:
                    _stop(child)


def smoke_live(
    major: int, *, config_dir: Path, expected_version: str, sql_groups: frozenset[str] = frozenset(),
) -> SmokeResult:
    """For cutover.start_and_verify, after releasing the spawn lock."""
    from nexus.commands.daemon import ensure_storage_supervisor  # noqa: PLC0415 - CLI imports the migration job

    creds = pp._read_credentials(config_dir / pp.CREDENTIALS_FILENAME)
    if major not in (17, 19) or not expected_version:
        raise RuntimeError("missing or invalid engine or PostgreSQL version")
    _require_major(Path(creds["PG_DATA"]), major)
    endpoint = ensure_storage_supervisor(config_dir).endpoint
    if endpoint.get("host") != "127.0.0.1" or not endpoint.get("token"):
        raise RuntimeError("the local engine did not publish an authenticated loopback endpoint")
    return check_engine(endpoint["port"], expected_version=expected_version, token=endpoint["token"],
                        sql_groups=sql_groups)


def verified_sql_groups(
    manifest: SourceManifest, verdict: ValidationVerdict, runner: QueryRunner,
) -> frozenset[str]:
    """Map .11's successful exact vector comparisons to the local bearer's model groups.

    Use the same manifest that produced the verdict. A global HNSW recall
    number cannot attest to a specific embedding model or tenant.
    """
    expected = sum(len(db.queries) for db in manifest.databases.values())
    db = manifest.databases.get(pp.NEXUS_DB_NAME)
    if not verdict.ok or not db or not expected or verdict.examined.get("exact_queries") != expected:
        return frozenset()
    ids = {q.collection for q in db.queries if q.table == "nexus.chunks" and q.tenant == "default"
           and q.grouping == "collection_id" and q.collection and q.top}
    if not ids:
        return frozenset()
    rows = runner.rows(pp.NEXUS_DB_NAME, (
        "SELECT collection_id::text AS id, embedding_model AS model FROM nexus.catalog_collections "
        "WHERE tenant_id = 'default' AND lifecycle_state = 'live'"
    ))
    return frozenset(row["model"] for row in rows if row["id"] in ids and row["model"])
