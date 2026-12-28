# SPDX-License-Identifier: AGPL-3.0-or-later
"""Real, disposable PG17 + engine source for the local PG19 migration gate."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

from nexus.daemon.binary_install import _PG_SIDECAR_NAME, binary_sidecar_path, verify_installed_binary
from nexus.daemon.binary_lifecycle import read_installed_provenance, well_known_binary_path
from nexus.daemon.storage_service_daemon import engine_launch_argv, stop_storage_service
from nexus.db import pg_bundle, pg_provision
from nexus.db.onnx_model_root import service_onnx_models_root
from nexus.db.service_bge_model import service_bge_engine_dir_mismatch, service_bge_model_present
from tests._child_process import pg_data_tempdir, stop_and_remove_cluster, stop_group
from tests._engine_substrate import _ambient_env
from tests.daemon._major_assets import _TARGET_TAG, MajorAssets, released_engine
from tests.db._service_fixture import wait_for_service
from tests.db._service_port import spawn_service_on_own_port

_LOOPBACK = "127.0.0.1"
_VECTOR_VERSION = "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
_PAIR_SUFFIXES = ("", ".next", ".pg17")


def _cli_env(home: Path, config: Path) -> dict[str, str]:
    keep = ("JAVA_HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "TEMP",
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "PROGRAMDATA", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432", "PROCESSOR_IDENTIFIER")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    return {
        **env,
        # The daemon resolves nx on PATH when it launches its supervisor.
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ.get("PATH") or os.defpath)),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData/Roaming"),
        "LOCALAPPDATA": str(home / "AppData/Local"),
        "PYTHONUTF8": "1",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "NEXUS_CONFIG_DIR": str(config),
        "NEXUS_SERVICE_TAG": _TARGET_TAG,
        "NX_LOCAL": "1",
        "NX_SERVICE_BIND": _LOOPBACK,
        "NX_REAPER_ENABLED": "false",
    }


def _model_root() -> Path:
    # Pytest can replace HOME. The gate reads an already provisioned model
    # from the caller's cache, using the same resolution as the engine suite.
    with _ambient_env():
        root = service_onnx_models_root().absolute()
        if service_bge_engine_dir_mismatch() or not service_bge_model_present():
            raise RuntimeError(
                f"The PG major-upgrade gate requires an existing BGE model and tokenizer under {root}. "
                "Provision them with NX_LOCAL=1 nx init --service before running the gate."
            )
        return root


@dataclass
class MajorCluster:
    """Product-provisioned cluster with an engine process owned by this fixture."""

    config: Path
    env: dict[str, str]
    pg_port: int
    _log_dir: Path
    _psql_user: str
    _psql_env: dict[str, str] = field(repr=False)
    _engine: subprocess.Popen | None = field(default=None, init=False, repr=False)

    @property
    def data_dir(self) -> Path:
        return self.config / "postgres"

    @property
    def source_bin(self) -> Path:
        return pg_bundle.bundle_bin_dir(pg_bundle.bundle_extract_root(self.config))

    def sql(self, query: str) -> str:
        """Run SQL against the live pair as its bootstrap user."""
        paths = self._bundle_paths()
        clients = (pg_provision.PgBinaries.from_dir(path).psql for path in paths)
        psql = next((path for path in clients if path.is_file()), None)
        if psql is None:
            raise RuntimeError(f"No bundled psql under {self.config}")
        cmd = [
            str(psql), "-XAtqw", "-v", "ON_ERROR_STOP=1",
            "-h", _LOOPBACK, "-p", str(self.pg_port),
            "-U", self._psql_user, "-d", pg_provision.NEXUS_DB_NAME, "-f", "-",
        ]
        result = subprocess.run(
            cmd, input=query, text=True, encoding="utf-8", capture_output=True,
            env=pg_provision._bundle_lib_env(cmd, self._psql_env), timeout=300,
        )
        if result.returncode:
            raise RuntimeError(f"Fixture psql failed (exit {result.returncode}): {result.stderr.strip()}")
        return result.stdout.strip()

    def start(self) -> None:
        """Start the installed engine and wait for Liquibase and the boot floor."""
        if self._engine is not None and self._engine.poll() is None:
            return
        creds = pg_provision._read_credentials(self.config / pg_provision.CREDENTIALS_FILENAME)
        engine_env = {**self.env, **{key: value for key, value in creds.items() if key.startswith("NX_")}}
        engine_env["NX_POOL_SIZE"] = "8"
        argv = engine_launch_argv(well_known_binary_path(self.config), "native", config_dir=self.config)
        engine, log, port = spawn_service_on_own_port(argv, engine_env, log_dir=self._log_dir, timeout=120)
        self._engine = engine
        try:
            wait_for_service(_LOOPBACK, port, proc=engine, log_path=log, timeout=120)
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Stop this fixture's engine and leave its PostgreSQL running."""
        if self._engine is not None:
            stop_group(self._engine)
            self._engine.wait(timeout=10)
            self._engine = None

    def _bundle_paths(self) -> tuple[Path, ...]:
        root = pg_bundle.bundle_extract_root(self.config)
        return tuple(pg_bundle.bundle_bin_dir(root.with_name(root.name + suffix)) for suffix in _PAIR_SUFFIXES)


def _remove_fixture(config_dir: Path) -> None:
    """The active tree can be absent or mismatched midway through a swap.

    Resolve pg_ctl by the major in each surviving data directory. The shared
    helper owns removal even when stopping one of the three slots fails.
    """
    root = pg_bundle.bundle_extract_root(config_dir)
    dirs = [pg_bundle.bundle_bin_dir(root.with_name(root.name + suffix)) for suffix in _PAIR_SUFFIXES]
    def stop_slots(argv: list[str], **kwargs: object) -> None:
        with ExitStack() as stops:
            for suffix in _PAIR_SUFFIXES:
                data = Path(argv[2] + suffix)
                if (data / "postmaster.pid").is_file():
                    stops.callback(_stop_postmaster, data, dirs)

    ctl = pg_provision.PgBinaries.from_dir(dirs[0]).pg_ctl
    stop_and_remove_cluster(ctl, config_dir / "postgres", remove_dir=config_dir, run=stop_slots)


def _stop_postmaster(data: Path, dirs: list[Path]) -> None:
    major = int((data / "PG_VERSION").read_text(encoding="ascii").strip())
    matching = next((path for path in dirs if pg_bundle.bundle_major(path) == major), None)
    if matching is None:
        raise RuntimeError(f"No PostgreSQL {major} pg_ctl for the fixture data directory {data}")
    ctl = str(pg_provision.PgBinaries.from_dir(matching).pg_ctl)
    result = pg_provision._run([ctl, "-D", str(data), "status"], check=False, timeout=15)
    if result.returncode == 3:  # stopped, but the pid file can survive an immediate halt
        (data / "postmaster.pid").unlink(missing_ok=True)
        return
    if result.returncode:
        raise RuntimeError(f"Fixture pg_ctl status failed for {data}: {result.stderr}")
    pg_provision._run([ctl, "-D", str(data), "-m", "fast", "stop"], timeout=60)


def _stop_supervisor(config: Path) -> None:
    result = stop_storage_service(config_dir=config)
    if result.stubborn or result.unsignalled or result.invisible:
        raise RuntimeError(f"Fixture storage service did not stop: {result}")


def _set_checksums(source: MajorCluster, enabled: bool) -> None:
    if (source.sql("SHOW data_checksums;") == "on") == enabled:
        return
    data_dir = source.data_dir
    bins = pg_provision.PgBinaries.from_dir(source.source_bin)
    pg_provision._run([str(bins.pg_ctl), "-D", str(data_dir), "-m", "fast", "stop"], timeout=60)
    mode = "--enable" if enabled else "--disable"
    checksums = bins.bin_dir / f"pg_checksums{bins.pg_ctl.suffix}"
    pg_provision._run([str(checksums), "-D", str(data_dir), mode], timeout=120)
    pg_provision._start_cluster(bins, data_dir, source.pg_port)


def _assert_source(source: MajorCluster, catalog: str, checksums: bool) -> None:
    assert source.sql("SHOW server_version_num;") == "170012"
    assert source.sql(_VECTOR_VERSION) == catalog
    assert source.sql("SELECT default_version FROM pg_available_extensions WHERE name = 'vector';") == "0.8.7"
    assert source.sql("SHOW data_checksums;") == ("on" if checksums else "off")
    for setting in ("fsync", "synchronous_commit", "full_page_writes"):
        assert source.sql(f"SHOW {setting};") == "on", f"rehearsal requires {setting}=on"
    assert int(source.sql("SELECT count(*) FROM public.databasechangelog;")) > 0


def install_released_engine(config_dir: Path) -> None:
    """The engine as ``install-binary`` leaves it: the released binary and its receipt."""
    released = released_engine()
    receipt = read_installed_provenance(released)
    if not receipt or receipt.get("tag") != _TARGET_TAG:
        raise RuntimeError(f"Expected engine {_TARGET_TAG} under {released}")
    binary, dest = well_known_binary_path(released), well_known_binary_path(config_dir)
    shutil.copy2(binary, dest)
    for name in receipt.get("support_files", {}):
        shutil.copyfile(binary.with_name(name), dest.with_name(name))
    shutil.copyfile(binary_sidecar_path(released), binary_sidecar_path(config_dir))
    verdict = verify_installed_binary(config_dir)
    if not verdict.ok:
        raise RuntimeError(verdict.reason)


@contextmanager
def cluster(tmp_path: Path, assets: MajorAssets, catalog: str, checksums: bool) -> Iterator[MajorCluster]:
    """Boot a PG17.12 source and retain its bundle, catalog version and checksum posture."""
    if catalog not in {"0.8.2", "0.8.7"}:
        raise ValueError(f"Unsupported source vector catalog {catalog}")
    model_root = _model_root()
    config_dir = Path(pg_data_tempdir("nx_major_"))
    env = {**_cli_env(tmp_path, config_dir), "NX_ONNX_MODEL_DIR": str(model_root)}
    try:
        with patch.dict(os.environ, env, clear=True):
            bundle_root = pg_bundle.bundle_extract_root(config_dir)
            pg_bundle.extract_bundle(assets.old if catalog == "0.8.2" else assets.source, bundle_root)
            result = pg_provision.provision(config_dir)
            psql_env = pg_provision._client_env(result.port)
            if psql_env is None:
                raise RuntimeError("Provisioning did not record the fixture superuser password")
            source = MajorCluster(
                config_dir, env, result.port, tmp_path / "major-engine",
                pg_provision.bootstrap_superuser(), psql_env,
            )
            assert source.sql(_VECTOR_VERSION) == catalog
            _set_checksums(source, checksums)
            if catalog == "0.8.2":
                # Exercise the same-major refresh with the original catalog
                # installed. The new bundle leaves the extension catalog alone.
                pg_bundle.extract_bundle(assets.source, bundle_root)
                pg_provision.provision(config_dir)
            service_dir = config_dir / "service"
            service_dir.mkdir(exist_ok=True)
            install_released_engine(config_dir)
            shutil.copyfile(assets.source, service_dir / assets.source.name)
            shutil.copyfile(assets.source.with_name(_PG_SIDECAR_NAME), service_dir / _PG_SIDECAR_NAME)
        try:
            source.start()
            _assert_source(source, catalog, checksums)
            yield source
        finally:
            source.stop()
    finally:
        with patch.dict(os.environ, env, clear=True):
            try:
                _stop_supervisor(config_dir)
            finally:
                _remove_fixture(config_dir)
