"""What the upgrade's private engine is launched with, and what the two engine smokes ask the database.

``smoke_private`` and ``smoke_live`` run for real against a stand-in engine over HTTP. Only the processes are faked:
PostgreSQL (a port), psql (canned rows) and the engine's ``Popen`` (which records its environment). The half that
runs a real PostgreSQL 19 and a real engine is ``test_pg_major_engine_smoke.py``.
"""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexus.daemon import storage_service_daemon as ssd
from nexus.daemon.local_engine_env import SEARCH_PCI_ENVS, apply_local_engine_env
from nexus.daemon.service_registry import ServiceRegistry, service_identity
from nexus.db import pg_bundle
from nexus.db import pg_provision as pp
from nexus.db.pg_upgrade import engine_smoke
from nexus.db.pg_upgrade import validate as v
from tests._child_process import java_executable
from tests.db.test_pg_major_engine_requests import _STATS, _Engine, engine  # noqa: F401 - engine is a fixture

_BGE = "bge-base-en-v15-768"
_LIVE_TOKEN = "live-root-token"
_UNSET = (
    "NEXUS_SERVICE_JAR", "NX_SERVICE_MAX_HEAP", "VOYAGE_API_KEY", "NX_VOYAGE_API_KEY", "NX_SERVICE_TOKEN", "NX_DATA_MOVE_SLEEP_MS", "NX_DATA_MOVE_THREADS",
    "NX_OWNERLESS_WRITE_MODE", "NX_CHUNK_KEY_CHECK_MODE", "NX_ENGINE_LOCAL", "DJL_CACHE_DIR", "ENGINE_CACHE_DIR",
    "NX_HTTPS_PROXY", "HTTPS_PROXY",
    *SEARCH_PCI_ENVS,
)


def _install_bge(root: Path) -> None:
    model = root / "bge-base-en-v1.5" / "onnx"
    model.mkdir(parents=True)
    (model / "model.onnx").write_bytes(b"model")
    (model / "tokenizer.json").write_bytes(b"tokenizer")


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An install with its own config and model directories and no Voyage key."""
    for name in _UNSET:
        monkeypatch.delenv(name, raising=False)
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(directory))
    monkeypatch.setenv("NX_ONNX_MODEL_DIR", str(tmp_path / "models"))
    binary = tmp_path / "nexus-service"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o700)
    monkeypatch.setenv("NEXUS_SERVICE_BIN", str(binary))
    return directory


@pytest.fixture
def bge(config_dir: Path, tmp_path: Path) -> None:
    _install_bge(tmp_path / "models")


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The rows the cluster answers the populated-model question with; empty is an empty install."""
    rows: list[dict[str, Any]] = []

    class Runner:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rows(self, database: str, sql: str) -> list[dict[str, Any]]:
            return rows if "collection_vector_stats" in sql else []

    monkeypatch.setattr(engine_smoke, "PsqlRunner", Runner)
    return rows


class _Launch:
    """Stands in for the private PostgreSQL and the engine process."""

    def __init__(self, port: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.argv: list[str] = []
        self.env: dict[str, str] = {}
        self.booted = False
        launch = self

        class Server:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                self.port = 41999

            def __enter__(self) -> Server:
                launch.booted = True
                return self

            def __exit__(self, *_exc: object) -> None:
                pass

        def popen(argv: list[str], *, env: dict[str, str], **_kwargs: Any) -> SimpleNamespace:
            launch.argv = list(argv)
            launch.env = dict(env)
            Path(env["NX_SERVICE_PORT_FILE"]).write_text(str(port), encoding="ascii")
            return SimpleNamespace(
                poll=lambda: None, terminate=lambda: None, kill=lambda: None, wait=lambda timeout=None: 0,
            )

        monkeypatch.setattr(engine_smoke, "PrivateServer", Server)
        monkeypatch.setattr(engine_smoke, "spawn_program", lambda *a, **kw: (popen(*a, **kw), None))


@pytest.fixture
def private(
    engine: _Engine, config_dir: Path, tmp_path: Path, database: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_Launch, Callable[[], Any]]:
    """``smoke_private`` over a staged directory, as a zero-argument call, and what it launched."""
    engine.ready()
    engine.reply(_STATS, [])
    launch = _Launch(engine.port, monkeypatch)
    pgdata = tmp_path / "postgres.next"
    pgdata.mkdir()
    (pgdata / "PG_VERSION").write_text("19\n")
    credentials = {
        "PG_DATA": str(tmp_path / "postgres"), "PG_PORT": "5433", "NX_DB_USER": "nexus_svc", "NX_DB_PASS": "svc",
        "NX_DB_ADMIN_USER": "admin", "NX_DB_ADMIN_PASS": "admin", "NX_SERVICE_TOKEN": _LIVE_TOKEN,
        pp.SUPERUSER_PASS_KEY: "super",
    }

    def smoke() -> Any:
        return engine_smoke.smoke_private(
            SimpleNamespace(psql=Path("/b/psql")), pgdata, credentials=credentials, config_dir=config_dir,
            expected_version="1.0.3", workdir=tmp_path / "work",
            validation=(v.SourceManifest({}), v.ValidationVerdict()),
        )

    return launch, smoke


def test_the_private_engine_gets_the_local_engine_settings(private, bge, tmp_path: Path) -> None:
    launch, smoke = private
    smoke()

    env = launch.env
    assert env["NX_ENGINE_LOCAL"] == "1"
    assert env["NX_DATA_MOVE_SLEEP_MS"] == "0" and env["NX_DATA_MOVE_THREADS"] == "3"
    assert env["NX_OWNERLESS_WRITE_MODE"] == "enforce" and env["NX_CHUNK_KEY_CHECK_MODE"] == "log-only"
    assert env["NX_SERVICE_PARENT_DEATH_EXIT"] == "1"
    assert env["DJL_CACHE_DIR"]
    assert env["NX_ONNX_MODEL_DIR"] == str(tmp_path / "models")
    assert Path(env["NX_ORT_NATIVE_DIR"]).parent.parent == tmp_path / "work"


def test_the_private_engine_runs_no_job_the_smoke_does_not_need(private, bge, monkeypatch) -> None:
    """Off for the private boot alone, whatever the operator's environment says; the supervisor's are untouched."""
    launch, smoke = private
    monkeypatch.setenv("NX_REAPER_ENABLED", "true")
    smoke()

    assert launch.env["NX_REAPER_ENABLED"] == "false"
    # A boot with the index builder off can write that into the cluster's gate-3 latch, so it is left on.
    assert "NX_SEARCH_PCI" not in launch.env
    supervised: dict[str, str] = {}
    apply_local_engine_env(supervised)
    assert "NX_REAPER_ENABLED" not in supervised


def test_an_operators_own_pacing_reaches_the_private_engine(private, bge, monkeypatch) -> None:
    launch, smoke = private
    monkeypatch.setenv("NX_DATA_MOVE_SLEEP_MS", "250")
    smoke()

    assert launch.env["NX_DATA_MOVE_SLEEP_MS"] == "250"


def test_an_operators_index_settings_reach_the_private_engine(private, bge, monkeypatch) -> None:
    """The supervisor hands the live engine its whole environment; the private one must index as that one does."""
    launch, smoke = private
    settings = {
        "NX_SEARCH_PCI": "0", "NX_SEARCH_PCI_BUILD_MEM_MB": "512", "NX_SEARCH_PCI_BUILD_MIN_ROWS": "1000",
        "NX_SEARCH_PCI_MAX_PER_LEAF": "4", "NX_SEARCH_PCI_REINDEX": "0", "NX_SEARCH_PCI_SWEEP_SECONDS": "60",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    smoke()

    assert {name: launch.env.get(name) for name in settings} == settings


@pytest.mark.parametrize("name", ["NX_HTTPS_PROXY", "HTTPS_PROXY"])
def test_the_private_engine_gets_the_operators_egress_proxy(private, bge, monkeypatch, name: str) -> None:
    """``EgressProxy`` reads these two names; without them a Voyage install behind a proxy fails the pre-swap check."""
    launch, smoke = private
    monkeypatch.setenv(name, "proxy.invalid:3128")
    smoke()

    assert launch.env.get(name) == "proxy.invalid:3128"


@pytest.mark.parametrize("opted_in", [False, True])
def test_the_private_engine_is_launched_as_the_supervisor_would_launch_it(
    private, bge, config_dir: Path, tmp_path: Path, monkeypatch, opted_in: bool,
) -> None:
    """A JVM launch only through the supervisor's own opt-in; heap bound and socket family included either way."""
    launch, smoke = private
    monkeypatch.setenv("NX_SERVICE_MAX_HEAP", "1g")
    jar = tmp_path / "service.jar"
    jar.write_bytes(b"jar")
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "jdk"))
    java = java_executable()
    java.parent.mkdir(parents=True)
    java.write_text("#!/bin/sh\n")
    java.chmod(0o700)
    if sys.platform == "win32":
        monkeypatch.setenv("PATH", str(java.parent) + os.pathsep + os.environ["PATH"])
    if opted_in:
        monkeypatch.setenv("NEXUS_SERVICE_JAR", str(jar))
    smoke()

    scratch = next(a for a in launch.argv if a.startswith("-Djava.io.tmpdir=")).partition("=")[2]
    assert Path(scratch).parent == tmp_path / "work"
    kind, artifact = ("jar", jar) if opted_in else ("native", tmp_path / "nexus-service")
    assert launch.argv == ssd.engine_launch_argv(
        artifact.resolve(), kind, config_dir=config_dir, jvm_properties=(f"-Djava.io.tmpdir={scratch}",),
    )
    assert Path(launch.argv[0]) == (java if opted_in else artifact.resolve())
    assert "-Xmx1g" in launch.argv and "-Djava.net.preferIPv4Stack=true" in launch.argv


def test_an_install_with_no_engine_is_refused_before_anything_boots(private, bge, monkeypatch) -> None:
    launch, smoke = private
    monkeypatch.delenv("NEXUS_SERVICE_BIN")

    with pytest.raises(ssd.StorageServiceStartError, match="No nexus-service launch artifact"):
        smoke()

    assert not launch.booted and not launch.env


def test_the_private_engine_keeps_the_live_token(private, bge) -> None:
    """The engine stores the token's hash in the cluster and rotates it on another, so a one-off would stay behind."""
    launch, smoke = private
    smoke()

    assert launch.env["NX_SERVICE_TOKEN"] == _LIVE_TOKEN


@pytest.mark.parametrize("models_installed", [False, True])
def test_a_voyage_install_gives_the_private_engine_its_key_and_profile(
    private, config_dir: Path, tmp_path: Path, models_installed: bool,
) -> None:
    launch, smoke = private
    if models_installed:
        _install_bge(tmp_path / "models")
    (config_dir / "config.yml").write_text(
        "local:\n  embed_model: voyage-context-3\ncredentials:\n  voyage_api_key: test-voyage-key\n",
    )
    smoke()

    assert launch.env["NX_VOYAGE_API_KEY"] == "test-voyage-key"
    assert launch.env["NX_EMBED_PROFILE"] == "voyage"


def test_a_bge_install_passes_no_key(private, bge) -> None:
    launch, smoke = private
    smoke()

    assert launch.env["NX_EMBED_PROFILE"] == "bge"
    assert "NX_VOYAGE_API_KEY" not in launch.env


def test_an_install_with_no_embedder_is_refused_before_anything_boots(private) -> None:
    launch, smoke = private

    with pytest.raises(engine_smoke.SmokeSetupError,
                       match=r"no embedder.*no Voyage key.*bge-base-en-v1.5/onnx/model.onnx"):
        smoke()

    assert not launch.booted and not launch.env


def test_the_private_smoke_fails_when_the_engine_lists_nothing_of_a_populated_database(
    private, bge, database: list[dict[str, Any]],
) -> None:
    _, smoke = private
    database.append({"model": _BGE, "collection": "knowledge", "has_documents": True})

    with pytest.raises(RuntimeError, match=rf"lists no populated collection.*{_BGE}"):
        smoke()


def test_the_private_smoke_requires_a_validation() -> None:
    with pytest.raises(TypeError, match="validation"):
        engine_smoke.smoke_private(  # type: ignore[call-arg]
            SimpleNamespace(), Path("/p.next"), credentials={}, config_dir=Path("/c"), expected_version="1.0.3",
            workdir=Path("/w"),
        )


def _bundle(monkeypatch: pytest.MonkeyPatch, config_dir: Path, *, major: int = 19) -> None:
    """The install's PostgreSQL programs: found under *config_dir*, of *major*. Nothing runs them here."""
    bin_dir = config_dir / "pg-bundle/bundle/bin"

    def discover(directory: Path | None = None) -> SimpleNamespace:
        assert directory == config_dir
        return SimpleNamespace(bin_dir=bin_dir, psql=bin_dir / "psql")

    monkeypatch.setattr(pp, "discover_pg_binaries", discover)
    monkeypatch.setattr(pg_bundle, "bundle_major", lambda found: major if found == bin_dir else None)


def _live_install(monkeypatch: pytest.MonkeyPatch, config_dir: Path, tmp_path: Path, endpoint: dict) -> None:
    """A running local service of this install: its lease is published under *config_dir*."""
    pgdata = tmp_path / "postgres"
    pgdata.mkdir()
    (pgdata / "PG_VERSION").write_text("19\n")
    (config_dir / pp.CREDENTIALS_FILENAME).write_text(
        f"PG_DATA={pgdata}\nPG_PORT=5433\n{pp.SUPERUSER_PASS_KEY}=super\n",
    )
    _bundle(monkeypatch, config_dir)
    record = ServiceRegistry(dir=config_dir, tier="storage_service", ttl=600).publish(
        service_identity(), endpoint=endpoint, version="1.0.3", owner_token="t",
    )
    monkeypatch.setattr("nexus.commands.daemon.ensure_storage_supervisor", lambda _directory: record)


@pytest.mark.parametrize("populated", [False, True])
def test_the_live_smoke_asks_the_cluster_what_the_engine_must_list(
    engine: _Engine, config_dir: Path, tmp_path: Path, database: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch, populated: bool,
) -> None:
    engine.ready()
    engine.reply(_STATS, [])
    _live_install(monkeypatch, config_dir, tmp_path,
                  {"host": "127.0.0.1", "port": engine.port, "token": _LIVE_TOKEN})

    def smoke() -> Any:
        return engine_smoke.smoke_live(19, config_dir=config_dir, expected_version="1.0.3")

    if not populated:
        assert smoke().searched == ()
        asked = {auth for _, path, auth, _ in engine.calls if path.startswith(("/v1/catalog", "/v1/vectors"))}
        assert asked == {f"Bearer {_LIVE_TOKEN}"}
        return
    database.append({"model": _BGE, "collection": "knowledge", "has_documents": True})
    with pytest.raises(RuntimeError, match=rf"lists no populated collection.*{_BGE}"):
        smoke()


def test_the_live_smoke_refuses_a_lease_that_carries_no_token(
    engine: _Engine, config_dir: Path, tmp_path: Path, database: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token the process's own lease publishes is another install's: nothing is asked of the engine with it."""
    endpoint = {"host": "127.0.0.1", "port": engine.port}
    _live_install(monkeypatch, config_dir, tmp_path, endpoint)
    ambient = tmp_path / "ambient"
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(ambient))
    ServiceRegistry(dir=ambient, tier="storage_service", ttl=600).publish(
        service_identity(), endpoint={**endpoint, "token": "of-another-install"}, version="1.0.3", owner_token="o",
    )

    with pytest.raises(RuntimeError, match="credential|token"):
        engine_smoke.smoke_live(19, config_dir=config_dir, expected_version="1.0.3")

    assert not engine.calls


@pytest.mark.expects_unresolvable_endpoint  # the token selector refuses with its credential-origin error
def test_the_live_smoke_sends_no_token_issued_for_another_engine(
    engine: _Engine, config_dir: Path, tmp_path: Path, database: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lease of this install names another port than the engine the start handed back: nothing is sent to it."""
    engine.ready()
    engine.reply(_STATS, [])
    _live_install(monkeypatch, config_dir, tmp_path, {"host": "127.0.0.1", "port": 1, "token": _LIVE_TOKEN})
    started = SimpleNamespace(endpoint={"host": "127.0.0.1", "port": engine.port})
    monkeypatch.setattr("nexus.commands.daemon.ensure_storage_supervisor", lambda _directory: started)

    with pytest.raises(RuntimeError, match="was not issued for"):
        engine_smoke.smoke_live(19, config_dir=config_dir, expected_version="1.0.3")

    assert not engine.calls


def test_the_live_smoke_sends_a_stored_service_token_ahead_of_the_leases(
    engine: _Engine, config_dir: Path, tmp_path: Path, database: list[dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine.ready()
    engine.reply(_STATS, [])
    _live_install(monkeypatch, config_dir, tmp_path,
                  {"host": "127.0.0.1", "port": engine.port, "token": "of-the-lease"})
    monkeypatch.setenv("NX_SERVICE_TOKEN", _LIVE_TOKEN)

    engine_smoke.smoke_live(19, config_dir=config_dir, expected_version="1.0.3")

    asked = {auth for _, path, auth, _ in engine.calls if path.startswith(("/v1/catalog", "/v1/vectors"))}
    assert asked == {f"Bearer {_LIVE_TOKEN}"}


def test_the_live_smoke_refuses_a_nexus_pg_bin_of_another_major(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``NEXUS_PG_BIN`` wins over the bundle under *config_dir*, so the major is read from what was picked."""
    real_discover, real_major = pp.discover_pg_binaries, pg_bundle.bundle_major
    _live_install(monkeypatch, config_dir, tmp_path, {})
    monkeypatch.setattr(pp, "discover_pg_binaries", real_discover)
    monkeypatch.setattr(pg_bundle, "bundle_major", real_major)
    override = tmp_path / "override"
    override.mkdir()
    for name in ("initdb", "pg_ctl", "psql", "createdb"):
        if sys.platform == "win32":
            name += ".exe"
        (override / name).write_text('#!/bin/sh\necho "pg_ctl (PostgreSQL) 17.12"\n')
        (override / name).chmod(0o700)
    if sys.platform == "win32":
        monkeypatch.setattr(pg_bundle, "bundle_major", lambda found: 17 if found == override else None)
    monkeypatch.setenv("NEXUS_PG_BIN", str(override))

    with pytest.raises(RuntimeError, match=re.escape(f"{override} are not PostgreSQL 19")):
        engine_smoke.smoke_live(19, config_dir=config_dir, expected_version="1.0.3")


@pytest.mark.parametrize("found", [17, None])
def test_the_live_smoke_refuses_programs_of_another_major_before_it_starts_anything(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, found: int | None,
) -> None:
    _live_install(monkeypatch, config_dir, tmp_path, {})
    _bundle(monkeypatch, config_dir, major=found)
    started: list[Path] = []
    monkeypatch.setattr("nexus.commands.daemon.ensure_storage_supervisor", started.append)

    with pytest.raises(RuntimeError, match="are not PostgreSQL 19"):
        engine_smoke.smoke_live(19, config_dir=config_dir, expected_version="1.0.3")

    assert started == []
