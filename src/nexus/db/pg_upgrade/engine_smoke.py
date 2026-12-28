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
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

import structlog

from nexus._winsec import make_user_dir
from nexus.config import get_credential, local_embed_profile
from nexus.daemon.local_engine_env import LOCAL_ENGINE_OPERATOR_ENVS, apply_local_engine_env
from nexus.daemon.service_registry import request_graceful_stop
from nexus.daemon.storage_service_daemon import local_engine_launcher
from nexus.db import pg_bundle
from nexus.db import pg_provision as pp
from nexus.db.onnx_model_root import ENV_MODEL_DIR, ENV_ORT_NATIVE_DIR, service_onnx_models_root
from nexus.db.pg_upgrade import state
from nexus.db.pg_upgrade.engine_requests import SmokeResult, check_engine
from nexus.db.pg_upgrade.private_server import PrivateServer, PsqlRunner, QueryRunner
from nexus.db.pg_upgrade.runner import spawn_program
from nexus.db.pg_upgrade.validate import SERVING_COLLECTION_SQL, SourceManifest, ValidationVerdict
from nexus.db.service_endpoint import discover_lease, host_port_url, select_service_token
from nexus.util.nx_argv import argv_off_cwd
from nexus.util.process_group import release

_log = structlog.get_logger(__name__)

_REQUIRED: tuple[str, ...] = (
    "NX_DB_USER", "NX_DB_PASS", "NX_DB_ADMIN_USER", "NX_DB_ADMIN_PASS", "NX_SERVICE_TOKEN",
)
_BIND_SECONDS: int = 180
_VOYAGE_KEY_ENV: str = "NX_VOYAGE_API_KEY"
_TOKEN_ENV: str = "NX_SERVICE_TOKEN"
#: The two files the engine's boot probes for before it builds the local embedder (``LocalModelProbe``).
_BGE_FILES: tuple[str, str] = ("bge-base-en-v1.5/onnx/model.onnx", "bge-base-en-v1.5/onnx/tokenizer.json")
#: The two names the engine's ``EgressProxy`` reads. The supervisor passes its whole environment on; without them a
#: Voyage install behind a proxy cannot embed in the private boot.
_PROXY_ENVS: tuple[str, str] = ("NX_HTTPS_PROXY", "HTTPS_PROXY")

#: The default tenant's embedding models that hold a live chunk in a live collection, read by the superuser from the
#: engine's own liveness view. ``superseded_by`` is read through ``to_jsonb`` because the name column is dropped by
#: a later data move and may or may not be there.
#: The chunk reaper deletes rows and no check here needs it: off for the private boot only. The per-collection index
#: builder stays on, as in the live engine: a boot with it off can record that in the cluster's gate-3 latch, which the
#: swapped-in copy would keep.
_SMOKE_JOBS_OFF: Mapping[str, str] = {"NX_REAPER_ENABLED": "false"}

_POPULATED_SQL: str = (
    "SELECT cc.embedding_model AS model, s.collection AS collection, EXISTS (SELECT 1 FROM nexus.catalog_documents d"
    " WHERE d.tenant_id = s.tenant_id AND d.physical_collection_id = cc.collection_id AND d.deleted_at IS NULL)"
    " AS has_documents FROM nexus.collection_vector_stats s JOIN nexus.catalog_collections cc"
    " ON cc.tenant_id = s.tenant_id AND cc.collection_id = s.collection_id"
    f" WHERE s.tenant_id = 'default' AND s.chunk_count > 0 AND {SERVING_COLLECTION_SQL}"
    " ORDER BY 1, 3 DESC, 2"
)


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


def _stop(child: subprocess.Popen[bytes], job: int | None) -> None:
    if job is not None:
        try:
            if child.poll() is None:
                request_graceful_stop(child.pid)
                try:
                    child.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    _log.warning("pg_major_private_engine_stop_timeout", pid=child.pid)
        finally:
            release(job)
            if child.poll() is None:
                child.wait(timeout=10)
        return
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)


class SmokeSetupError(RuntimeError):
    """The engine check could not start, and the message says what to do about it."""


def _embedder_env() -> dict[str, str]:
    """The private engine's embedder settings, as the supervisor sets them for the engine this client pins.

    Raises when neither embedder can be built, before anything is booted: the engine would exit on the same ground.
    """
    try:
        profile = local_embed_profile()
    except Exception as exc:  # noqa: BLE001 - a malformed config.yml does not stop the supervisor's spawn either
        _log.warning("pg_upgrade_embed_profile_unreadable", error=type(exc).__name__, fallback="bge")
        profile = "bge"
    env = {"NX_EMBED_PROFILE": profile}
    # The pinned engine serves both families, so a key from the credential chain always reaches it.
    key = os.environ.get(_VOYAGE_KEY_ENV) or get_credential("voyage_api_key")
    if key:
        env[_VOYAGE_KEY_ENV] = key
    root = service_onnx_models_root().absolute()
    missing = [name for name in _BGE_FILES if not (root / name).is_file()]
    if missing and not key.strip():
        raise SmokeSetupError(
            "the private engine would have no embedder: no Voyage key is configured and the local bge model is not "
            f"installed (missing under {root}: {', '.join(missing)}). Run `nx init --service` to install the model, "
            "or set the key with `nx config set voyage_api_key`, then run the upgrade again"
        )
    return env


def _engine_env(
    credentials: Mapping[str, str], pgdata: Path, db_port: int, scratch: Path, embedder: Mapping[str, str],
) -> dict[str, str]:
    inherited = ("PATH", "JAVA_HOME", "LANG", "HOME", "LC_ALL", *_PROXY_ENVS, *LOCAL_ENGINE_OPERATOR_ENVS)
    env = {k: os.environ[k] for k in inherited if k in os.environ}
    if os.name == "nt":
        env.update({k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "USERPROFILE", "LOCALAPPDATA") if k in os.environ})
        env.update(TEMP=str(scratch), TMP=str(scratch))
    env.update({k: credentials[k] for k in _REQUIRED})
    # The live token, not a one-off: the engine stores its hash as the cluster's root token row and rotates the row
    # when a boot presents another, so a random one would be left in the copy that is swapped in.
    if token := os.environ.get(_TOKEN_ENV, "").strip():
        env[_TOKEN_ENV] = token
    jdbc = f"jdbc:postgresql://127.0.0.1:{db_port}/{pp.NEXUS_DB_NAME}"
    env.update(
        NX_DB_URL=jdbc, NX_DB_ADMIN_URL=jdbc, NX_PG_DATA_DIR=str(pgdata),
        NX_SERVICE_BIND="127.0.0.1", NX_SERVICE_PORT="0", NX_SERVICE_PORT_FILE=str(scratch / "port"),
        TMPDIR=str(scratch), **embedder,
    )
    env[ENV_ORT_NATIVE_DIR] = str(scratch / "ort")
    apply_local_engine_env(env)
    env.update(_SMOKE_JOBS_OFF)
    env[ENV_MODEL_DIR] = str(service_onnx_models_root().absolute())  # the engine's cwd is the scratch directory
    return env


def _require_major(data: Path, major: int) -> None:
    if data.is_symlink() or data.is_junction() or (data / "PG_VERSION").read_text(encoding="ascii").strip() != str(major):
        raise RuntimeError(f"expected a local PostgreSQL {major} data directory")


def smoke_private(
    bins: pp.PgBinaries, pgdata: Path, *, credentials: Mapping[str, str], config_dir: Path, expected_version: str,
    workdir: Path, validation: tuple[SourceManifest, ValidationVerdict], avoid_ports: Iterable[int] = (),
    on_spawn: Callable[[int, Path], None] | None = None,
) -> SmokeResult:
    """Start the staged copy, check it through the pinned engine, stop both. Raises on any failure.

    The engine is the one the supervisor would launch from *config_dir*, with its command line. *on_spawn* gets
    its pid and working directory, for the job's record of what to stop after a crash.
    """
    source = Path(credentials["PG_DATA"])
    if not source.is_absolute() or pgdata != source.with_name(source.name + ".next"):
        raise RuntimeError("private engine requires the staged PG_DATA.next directory")
    _require_major(pgdata, 19)
    if not expected_version or any(not credentials.get(key) for key in _REQUIRED):
        raise RuntimeError("missing engine version or provisioned database credentials")
    if not validation[1].ok:
        raise RuntimeError("cannot boot a private engine after failed target validation")
    embedder = _embedder_env()
    launch = local_engine_launcher(config_dir.absolute())  # the engine's cwd is the scratch directory
    avoid = {*avoid_ports, int(credentials["PG_PORT"])}
    workdir = workdir.absolute()
    make_user_dir(workdir)
    with PrivateServer(bins, pgdata, workdir, avoid_ports=avoid) as pg:
        if pg.port in avoid:
            raise RuntimeError("private PostgreSQL port overlaps a reserved endpoint")
        runner = PsqlRunner(bins.psql, port=pg.port, user=pp.bootstrap_superuser(),
                            password=credentials[pp.SUPERUSER_PASS_KEY])
        sql_groups = verified_sql_groups(*validation, runner)
        with tempfile.TemporaryDirectory(prefix="smoke-", dir=workdir) as tmp:
            scratch = Path(tmp)
            env = _engine_env(credentials, pgdata, pg.port, scratch, embedder)
            with tempfile.NamedTemporaryFile(prefix="engine-", suffix=".log", dir=workdir, delete=False) as log:
                child, job = spawn_program(
                    argv_off_cwd(launch(jvm_properties=(f"-Djava.io.tmpdir={scratch}",))), cwd=scratch, env=env,
                    stdout=log,
                )
                try:
                    if on_spawn is not None:
                        on_spawn(child.pid, scratch)
                    port = _wait_for_port(child, scratch / "port", Path(log.name))
                    result = check_engine(port, expected_version=expected_version, token=env[_TOKEN_ENV],
                                          sql_groups=sql_groups, populated=lambda: populated_groups(runner))
                    if child.poll() is not None:
                        raise RuntimeError("private engine exited during the service check")
                    return result
                finally:
                    _stop(child, job)


def smoke_live(major: int, *, config_dir: Path, expected_version: str) -> SmokeResult:
    """For cutover.start_and_verify, after releasing the spawn lock:
    ``partial(smoke_live, config_dir=..., expected_version=...)`` is the whole contract.

    The model groups the private check proved by SQL come from the upgrade record. The programs are
    ``NEXUS_PG_BIN`` when set, else the bundle under *config_dir*; either must report *major*, so an override of
    another major is refused. The bearer is the process's ``NX_SERVICE_TOKEN``, else its saved ``service_token``
    when that was issued for the engine's origin, else the token in *config_dir*'s service lease.
    """
    from nexus.commands.daemon import ensure_storage_supervisor  # noqa: PLC0415 - CLI imports the migration job

    creds = pp._read_credentials(config_dir / pp.CREDENTIALS_FILENAME)
    if major not in (17, 19) or not expected_version:
        raise RuntimeError("missing or invalid engine or PostgreSQL version")
    _require_major(Path(creds["PG_DATA"]), major)
    bins = pp.discover_pg_binaries(config_dir)
    if pg_bundle.bundle_major(bins.bin_dir) != major:
        raise RuntimeError(f"the PostgreSQL programs at {bins.bin_dir} are not PostgreSQL {major}")
    record = state.read_state(config_dir)
    sql_groups = frozenset(record.smoke_omitted_groups) if record is not None else frozenset()
    endpoint = ensure_storage_supervisor(config_dir).endpoint
    if endpoint.get("host") != "127.0.0.1":
        raise RuntimeError("the local engine did not publish a loopback endpoint")
    # The bearer every client would use for this origin, with the lease of this install and not of the process's own.
    picked = select_service_token(
        host_port_url(endpoint["host"], endpoint["port"]), lease=lambda: discover_lease(config_dir), allow_mint=False,
    )
    if picked is None:
        raise RuntimeError("no credential for the local engine: its lease carries no token")
    creds = pp._read_credentials(config_dir / pp.CREDENTIALS_FILENAME)  # the start may have moved the cluster's port
    runner = PsqlRunner(bins.psql, port=int(creds["PG_PORT"]), user=pp.bootstrap_superuser(),
                        password=creds[pp.SUPERUSER_PASS_KEY])
    return check_engine(endpoint["port"], expected_version=expected_version, token=picked[0],
                        sql_groups=sql_groups, populated=lambda: populated_groups(runner))


def populated_groups(runner: QueryRunner) -> dict[str, str | None]:
    """The default tenant's populated embedding models, asked of the cluster and not of the engine under test.

    Each model maps to one of its collections that has a live document, or ``None`` when none has.
    """
    groups: dict[str, str | None] = {}
    for row in runner.rows(pp.NEXUS_DB_NAME, _POPULATED_SQL):
        if groups.get(row["model"]) is None:
            groups[row["model"]] = row["collection"] if row["has_documents"] else None
    return groups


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
        "SELECT cc.collection_id::text AS id, cc.embedding_model AS model FROM nexus.catalog_collections cc"
        f" WHERE cc.tenant_id = 'default' AND {SERVING_COLLECTION_SQL}"
    ))
    return frozenset(row["model"] for row in rows if row["id"] in ids and row["model"])
